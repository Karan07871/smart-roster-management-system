"""Short-lived SQLAlchemy sessions and roster operations used by Streamlit."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, selectinload

from database import (
    Brand, CompOff, CompOffUse, Employee, LeaveRequest, Pod, Process, RosterEntry,
    RosterEntryProcess, get_engine,
)
from engine.scheduler import Allocation, SolverStatus, StaffingRequirement, _load_inputs
from engine.validator import Severity, _assess, validate_saved_roster


_active_engine = ContextVar("smartroster_ui_engine", default=None)


def ui_engine():
    engine = _active_engine.get()
    return engine if engine is not None else get_engine()


@contextmanager
def using_engine(engine):
    token = _active_engine.set(engine)
    try:
        yield
    finally:
        _active_engine.reset(token)


def read_session():
    return Session(ui_engine())


def read_all(model):
    with read_session() as session:
        return list(session.scalars(select(model).order_by(model.id)))


def transaction(operation):
    with read_session() as session, session.begin():
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        return operation(session)


def save_record(model, record_id, values, *, check=None):
    def save(session):
        row = session.get(model, record_id) if record_id is not None else model()
        if row is None:
            raise ValueError("This record no longer exists. Reload the page.")
        if check:
            check(session, row, values)
        for field, value in values.items():
            setattr(row, field, value)
        session.add(row)

    transaction(save)


def clean(value, label):
    value = value.strip()
    if not value:
        raise ValueError(f"{label} is required.")
    return value


@dataclass
class Directory:
    employees: dict
    pods: dict
    brands: dict
    processes: dict
    brand_pods: dict
    employee_pods: dict
    pod_leads: dict
    active_employees: int


def directory():
    with read_session() as session:
        employees = list(session.scalars(select(Employee).order_by(Employee.full_name)))
        brands = list(session.scalars(select(Brand).order_by(Brand.name)))
        pods = list(session.scalars(select(Pod).order_by(Pod.name)))
        return Directory(
            {row.id: f"{row.full_name} ({row.employee_code})" for row in employees},
            {row.id: row.name for row in pods},
            {row.id: row.name for row in brands},
            {row.id: row.name for row in session.scalars(select(Process).order_by(Process.name))},
            {row.id: row.pod_id for row in brands},
            {row.id: row.pod_id for row in employees},
            {row.id: row.pod_lead_id for row in pods},
            sum(row.is_active for row in employees),
        )


def roster_snapshot(period, preview=None, *, include_calendar=False):
    with read_session() as session:
        inputs = _load_inputs(session, period.year, period.month, period.region)
        rows = inputs.existing_in_month
        stale = False
        if preview is not None:
            has_plan = preview.status in {SolverStatus.FEASIBLE, SolverStatus.OPTIMAL}
            stale = preview.existing_allocations != rows or (has_plan and preview.reviewed_demand != inputs.demand)
            rows = preview.existing_allocations + preview.allocations
        snapshot = inputs.existing, rows, inputs.demand, _assess(inputs, rows), stale
        if include_calendar:
            return (*snapshot, inputs.approved_leave, inputs.compensatory_leave, inputs.preferences, inputs.holidays)
        return snapshot


def roster_rows(rows, names):
    return [
        {
            "Date": row.day.isoformat(),
            "Employee": names.employees.get(row.employee_id, str(row.employee_id)),
            "Home pod": names.pods.get(names.employee_pods.get(row.employee_id), "Unknown"),
            "Brand pod": names.pods.get(names.brand_pods.get(row.brand_id), "Unknown"),
            "Brand": names.brands.get(row.brand_id, str(row.brand_id)),
            "Shift": row.shift_name,
            "Processes": ", ".join(names.processes.get(pid, str(pid)) for pid in row.process_ids),
        }
        for row in sorted(rows)
    ]


def coverage_rows(demand, assessment, names, group):
    totals, gaps = Counter(), Counter()
    for need in demand:
        name = (names.pods.get(names.brand_pods.get(need.brand_id), "Unknown") if group == "Pod"
                else need.brand_name)
        totals[name] += need.minimum_staff
        gaps[name] += assessment.shortages.get(need, 0)
    return [{group: name, "Covered": totals[name] - gaps[name], "Uncovered": gaps[name],
             "Coverage": (totals[name] - gaps[name]) / totals[name]} for name in sorted(totals)]


def get_findings(period):
    with read_session() as session:
        return validate_saved_roster(session, period.year, period.month, region=period.region)


def decide_leave(request_id, decision, region):
    if decision not in ("approved", "rejected"):
        raise ValueError("Select a valid decision.")

    def save(session):
        request = session.get(LeaveRequest, request_id)
        if request is None or request.status != "pending":
            raise ValueError("This leave request is no longer pending.")
        request.status = decision
        session.flush()
        if decision == "rejected":
            return 0
        affected = session.scalars(select(RosterEntry.roster_date).where(
            RosterEntry.employee_id == request.employee_id,
            RosterEntry.roster_date.between(request.start_date, request.end_date),
        ))
        months = {(day.year, day.month) for day in affected}
        return sum(
            finding.code == "approved_leave" and finding.employee_id == request.employee_id
            and request.start_date <= finding.day <= request.end_date
            for year, month in months
            for finding in validate_saved_roster(session, year, month, region=region).findings
        )

    return transaction(save)


@dataclass(frozen=True)
class ManualChange:
    baseline: tuple[Allocation, ...]
    previous: Allocation | None
    proposed: Allocation
    reviewed_gaps: tuple[tuple[StaffingRequirement, int], ...] = ()


def _review(inputs, change):
    if inputs.existing != change.baseline:
        raise ValueError("The saved roster changed. Review the edit again.")
    new = change.proposed
    if not inputs.first <= new.day.toordinal() <= inputs.last:
        raise ValueError("Select a date within the planning month.")
    current = inputs.existing_in_month
    if change.previous and change.previous not in current:
        raise ValueError("The selected allocation is no longer saved.")
    if new == change.previous:
        raise ValueError("Change at least one allocation field.")
    before = _assess(inputs, current)
    after = _assess(inputs, tuple(row for row in current if row != change.previous) + (new,))
    known = {finding for finding in before.findings if finding.severity == Severity.ERROR}
    errors = tuple(
        finding for finding in after.findings if finding.severity == Severity.ERROR
        and (finding not in known or finding.employee_id == new.employee_id)
    )
    changes = tuple(
        (need, missing - before.shortages.get(need, 0))
        for need, missing in after.shortages.items() if missing > before.shortages.get(need, 0)
    )
    return errors, changes


def review_manual(period, change):
    with read_session() as session:
        return _review(_load_inputs(session, period.year, period.month, period.region), change)


def save_manual(period, change, *, approved=False, accept_gaps=False):
    if approved is not True:
        raise PermissionError("Approve the reviewed roster change before saving.")

    def save(session):
        inputs = _load_inputs(session, period.year, period.month, period.region)
        errors, gaps = _review(inputs, change)
        if errors:
            raise ValueError(errors[0].explanation)
        if gaps != change.reviewed_gaps:
            raise ValueError("The staffing impact changed. Review and approve the manual edit again.")
        if gaps and accept_gaps is not True:
            raise ValueError("Acknowledge the staffing impact before saving.")
        previous = change.previous
        if previous is not None:
            entry = session.scalar(select(RosterEntry).options(selectinload(RosterEntry.processes)).where(
                RosterEntry.roster_date == previous.day,
                RosterEntry.employee_id == previous.employee_id,
            ))
        else:
            entry = RosterEntry()
            session.add(entry)
        new = change.proposed
        entry.roster_date, entry.employee_id = new.day, new.employee_id
        entry.brand_id, entry.shift_name = new.brand_id, new.shift_name
        old = {link.process_id for link in entry.processes}
        entry.processes[:] = [link for link in entry.processes if link.process_id in new.process_ids]
        entry.processes.extend(RosterEntryProcess(process_id=pid) for pid in new.process_ids if pid not in old)

    transaction(save)


def comp_off_usage():
    with read_session() as session:
        if not inspect(session.connection()).has_table(CompOffUse.__tablename__):
            return None
        return {row.comp_off_id: row.taken_on for row in session.scalars(select(CompOffUse))}


def record_comp_off(credit_id: int, taken_on: date, *, approved: bool) -> int:
    if approved is not True:
        raise PermissionError("Confirm approval of the compensatory leave date.")

    def record(session):
        if not inspect(session.connection()).has_table(CompOffUse.__tablename__):
            raise ValueError("The compensatory leave migration is required for this database.")
        credit = session.get(CompOff, credit_id)
        if credit is None or credit.status != "approved":
            raise ValueError("Select an approved earned credit.")
        if taken_on < credit.comp_off_date:
            raise ValueError("The leave date must be on or after the earned date.")
        if session.get(CompOffUse, credit_id) is not None:
            raise ValueError("This credit has already been used.")
        if session.scalar(select(CompOffUse.comp_off_id).join(
            CompOff, CompOff.id == CompOffUse.comp_off_id,
        ).where(CompOff.employee_id == credit.employee_id, CompOffUse.taken_on == taken_on)) is not None:
            raise ValueError("The employee already has compensatory leave on this date.")
        if session.scalar(select(LeaveRequest.id).where(
            LeaveRequest.employee_id == credit.employee_id, LeaveRequest.status == "approved",
            LeaveRequest.start_date <= taken_on, LeaveRequest.end_date >= taken_on,
        ).limit(1)) is not None:
            raise ValueError("The employee already has approved leave on this date.")
        session.add(CompOffUse(comp_off_id=credit_id, taken_on=taken_on))
        return int(session.scalar(select(RosterEntry.id).where(
            RosterEntry.employee_id == credit.employee_id, RosterEntry.roster_date == taken_on,
        )) is not None)

    return transaction(record)
