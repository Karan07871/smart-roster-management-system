"""Exercise the scheduling engine with isolated SQLite databases."""

import json
from datetime import date, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from ortools.sat.python import cp_model

from data.seed_data import seed_database
from database import (
    Brand, BrandProcessRule, CompOff, Employee, EmployeeAssignment, Holiday,
    LeaveRequest, Pod, Process, RosterEntry, WeeklyOffPreference,
    dispose_engine, get_engine, init_db,
)
from engine.scheduler import SolverStatus, generate_roster, preview_roster, save_roster


@pytest.fixture
def session(tmp_path):
    engine = get_engine(f"sqlite:///{(tmp_path / 'scheduler.db').as_posix()}")
    init_db(engine)
    try:
        with Session(engine, expire_on_commit=False) as session:
            yield session
    finally:
        dispose_engine(engine)


def employee(session, code="A", weekly=7, consecutive=7):
    pod = session.scalar(select(Pod))
    if pod is None:
        pod = Pod(name="Test Pod")
        session.add(pod)
    row = Employee(
        employee_code=code, full_name=code, email=f"{code}@example.com", pod=pod,
        max_work_days_per_week=weekly, max_consecutive_work_days=consecutive,
    )
    session.add(row)
    session.flush()
    return row


def rule(session, name="Support", *, brand_name="Brand", days=(0,), shift="Day",
         minimum=1, holiday_policy="closed"):
    brand = session.scalar(select(Brand).where(Brand.name == brand_name))
    if brand is None:
        brand = Brand(name=brand_name, pod=session.scalar(select(Pod)))
    row = BrandProcessRule(
        brand=brand, process=Process(name=name), working_days=list(days), shift_name=shift,
        minimum_staff=minimum, public_holiday_policy=holiday_policy,
    )
    session.add(row)
    session.flush()
    return row


def qualify(session, worker, demand, start=date(2026, 12, 1), end=date(2026, 12, 7), active=True):
    session.add(EmployeeAssignment(
        employee=worker, brand=demand.brand, process=demand.process,
        effective_from=start, effective_to=end, active=active,
    ))


def december(session):
    session.commit()
    return generate_roster(session, 2026, 12)


def test_shared_process_coverage_preview_and_explicit_save(session):
    worker = employee(session)
    first = rule(session, "Support")
    second = rule(session, "Email")
    for demand in (first, second):
        qualify(session, worker, demand, end=None)
    result = december(session)
    assert result.status == SolverStatus.OPTIMAL
    assert result.full_coverage_possible is True
    assert len(result.allocations) == 4
    assert all(row.process_ids == (first.process_id, second.process_id) for row in result.allocations)
    assert json.loads(json.dumps(preview_roster(result)))["allocations"][0]["day"] == "2026-12-07"
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 0
    session.rollback()
    assert save_roster(result, engine=session.bind) == 4
    with pytest.raises(ValueError, match="existing roster changed"):
        save_roster(result, engine=session.bind)
    regenerated = december(session)
    assert len(regenerated.existing_allocations) == 4
    assert regenerated.allocations == ()


@pytest.mark.parametrize("different_brand", [False, True])
def test_competing_allocations_and_shortage_reason(session, different_brand):
    worker = employee(session)
    first = rule(session)
    second = rule(session, "Email", brand_name="Other" if different_brand else "Brand", shift="Evening")
    for demand in (first, second):
        qualify(session, worker, demand)
    result = december(session)
    assert result.status == SolverStatus.OPTIMAL
    assert result.full_coverage_possible is False
    assert len(result.allocations) == 1
    shortage = next(row for row in result.shortages if row.requirement.day.day == 7)
    assert shortage.confirmed_causes == ()
    assert any("competing" in reason for reason in shortage.possible_causes)
    assert result.required_staff == 8


def test_regional_holidays_leave_and_earned_comp_off(session):
    absent = employee(session)
    available = employee(session, "B")
    open_rule = rule(session, days=(0, 1, 2, 6), holiday_policy="work")
    closed_rule = rule(session, "Email", days=(0, 1, 2, 6))
    for worker, demand in ((absent, open_rule), (available, closed_rule)):
        qualify(session, worker, demand, end=date(2026, 12, 9))
    session.add_all([
        Holiday(holiday_date=date(2026, 12, 7), name="Local", region="IN"),
        Holiday(holiday_date=date(2026, 12, 6), name="Foreign", region="US"),
        LeaveRequest(employee=absent, start_date=date(2026, 12, 7), end_date=date(2026, 12, 8),
                     leave_type="annual", status="approved", reason="Test"),
        LeaveRequest(employee=available, start_date=date(2026, 12, 8), end_date=date(2026, 12, 8),
                     leave_type="annual", status="pending", reason="Test"),
        CompOff(employee=available, comp_off_date=date(2026, 12, 6), status="approved"),
    ])
    result = december(session)
    first_days = {row.day.day for row in result.allocations if row.employee_id == absent.id}
    second_days = {row.day.day for row in result.allocations if row.employee_id == available.id}
    assert first_days == {1, 2, 6, 9}
    assert second_days == {1, 2, 6, 8, 9}
    leave_shortages = [row for row in result.shortages if "1 excluded: approved leave." in row.confirmed_causes]
    assert {row.requirement.day.day for row in leave_shortages} == {7, 8}


def test_employee_and_assignment_activity_and_inclusive_dates(session):
    worker = employee(session)
    inactive = employee(session, "B")
    inactive.is_active = False
    wrong_assignment = employee(session, "C")
    demand = rule(session, days=(0, 1, 2))
    qualify(session, worker, demand, start=date(2026, 12, 8), end=date(2026, 12, 8))
    qualify(session, inactive, demand, end=None)
    qualify(session, wrong_assignment, demand, end=None, active=False)
    result = december(session)
    assert [(row.day, row.employee_id) for row in result.allocations] == [(date(2026, 12, 8), worker.id)]


@pytest.mark.parametrize(("weekly", "consecutive", "prior", "following", "expected"), [
    (2, 7, [date(2026, 11, 30)], [date(2027, 1, 1)], 8),
    (7, 2, [date(2026, 11, 29), date(2026, 11, 30)], [date(2027, 1, 1), date(2027, 1, 2)], 20),
])
def test_work_limits_include_both_month_boundaries(session, weekly, consecutive, prior, following, expected):
    worker = employee(session, weekly=weekly, consecutive=consecutive)
    demand = rule(session, days=range(7))
    qualify(session, worker, demand, end=None)
    session.add_all(
        RosterEntry(employee=worker, brand=demand.brand, shift_name="Day", roster_date=day)
        for day in prior + following
    )
    result = december(session)
    days = {row.day for row in result.allocations}
    assert len(days) == expected
    worked = days | set(prior + following)
    for day in worked:
        monday = day - timedelta(days=day.weekday())
        assert sum(monday <= other < monday + timedelta(days=7) for other in worked) <= weekly
        assert not all(day + timedelta(days=offset) in worked for offset in range(consecutive + 1))
    if consecutive == 2:
        assert date(2026, 12, 1) not in days
        assert date(2026, 12, 31) not in days


def test_preferences_and_fairness_are_secondary_to_coverage(session):
    first = employee(session, "A")
    second = employee(session, "B")
    demand = rule(session, days=(0, 1, 2, 3))
    qualify(session, first, demand)
    qualify(session, second, demand, start=date(2026, 12, 2))
    session.add_all([
        WeeklyOffPreference(employee=first, weekday=1, priority=1),
        WeeklyOffPreference(employee=first, weekday=0, priority=1),
        WeeklyOffPreference(employee=second, weekday=0, priority=2),
    ])
    result = december(session)
    rows = {row.day.day: row.employee_id for row in result.allocations}
    assert rows[1] == first.id
    assert rows[7] == second.id
    assert list(rows.values()).count(first.id) == 2
    assert list(rows.values()).count(second.id) == 2
    assert result.preference_violations == 2


def test_invalid_fixed_allocation_makes_model_infeasible(session):
    worker = employee(session)
    demand = rule(session)
    session.add(RosterEntry(employee=worker, brand=demand.brand, shift_name="Day",
                            roster_date=date(2026, 12, 7)))
    result = december(session)
    assert result.status == SolverStatus.INFEASIBLE
    assert result.full_coverage_possible is False
    assert result.issues
    with pytest.raises(ValueError, match="solver solution"):
        save_roster(result, engine=session.bind)


def test_unknown_solver_status_does_not_claim_infeasibility(session, monkeypatch):
    monkeypatch.setattr(cp_model.CpSolver, "solve", lambda self, model: cp_model.UNKNOWN)
    result = december(session)
    assert result.status == SolverStatus.UNKNOWN
    assert result.full_coverage_possible is None
    assert result.shortages == ()


def test_save_rechecks_availability(session):
    worker = employee(session)
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    result = december(session)
    worker.is_active = False
    session.commit()
    with pytest.raises(ValueError, match="no longer valid"):
        save_roster(result, engine=session.bind)
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 0


def test_december_2026_seeded_roster(session):
    seed_database(session)
    result = december(session)
    assert result.status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE)
    assert result.full_coverage_possible is False
    assert result.allocations and result.shortages
    assert not result.issues
    assert len({(row.employee_id, row.day) for row in result.allocations}) == len(result.allocations)
    aaranya_leave = [
        row for row in result.shortages
        if row.requirement.brand_name == "Aaranya Naturals" and "1 excluded: approved leave." in row.confirmed_causes
    ]
    assert {row.requirement.day.day for row in aaranya_leave} == {10, 11, 12}
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 0
