from dataclasses import replace
from datetime import date

from database import Holiday, RosterEntry, RosterEntryProcess, WeeklyOffPreference
from engine.scheduler import Allocation, save_roster
from engine.validator import Severity, validate_preview, validate_saved_roster
from test_scheduler import december, employee, qualify, rule, session


def test_valid_preview_and_saved_roster_cover_two_processes(session):
    worker = employee(session)
    first = rule(session)
    second = rule(session, "Email")
    for demand in (first, second):
        qualify(session, worker, demand, end=None)
    preview = december(session)
    result = validate_preview(session, preview)
    assert result.is_valid and result.fully_staffed
    assert result.covered_staff == result.required_staff == 8
    assert not result.findings
    session.rollback()
    assert save_roster(preview, engine=session.bind) == 4
    assert validate_saved_roster(session, 2026, 12) == result
    assert any(f.code == "stale_preview" for f in validate_preview(session, preview).findings)


def test_invalid_preview_reports_independent_findings(session):
    worker = employee(session)
    inactive = employee(session, "B")
    inactive.is_active = False
    first = rule(session)
    second = rule(session, "Other", brand_name="Other Brand")
    qualify(session, worker, first, start=date(2026, 12, 8), end=None)
    session.add_all([
        Holiday(holiday_date=date(2026, 12, 7), name="Test holiday", region="IN"),
        WeeklyOffPreference(employee=worker, weekday=0, priority=1),
    ])
    preview = december(session)
    day = date(2026, 12, 7)
    rows = (
        Allocation(day, worker.id, first.brand_id, "Evening", (first.process_id, second.process_id)),
        Allocation(day, worker.id, first.brand_id, "Day", ()),
        Allocation(date(2026, 12, 8), inactive.id, first.brand_id, "Day", (first.process_id,)),
    )
    report = validate_preview(session, replace(preview, allocations=rows))
    errors = {f.code for f in report.findings if f.severity == Severity.ERROR}
    assert errors == {
        "invalid_shift", "invalid_assignment", "invalid_process_coverage",
        "holiday_closed", "double_booking", "calendar_closed", "inactive_employee",
    }
    assert any(f.severity == Severity.INFO and f.code == "weekly_off_preference" for f in report.findings)
    assert any(f.severity == Severity.WARNING and f.assigned_staff == 0 for f in report.findings)
    assert not report.is_valid and not report.fully_staffed


def test_saved_roster_flags_work_limits_crossing_the_month_boundary(session):
    worker = employee(session, weekly=1, consecutive=1)
    demand = rule(session, days=range(7))
    qualify(session, worker, demand, start=date(2026, 11, 1), end=None)
    for day in (date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 1)):
        session.add(RosterEntry(
            employee=worker, brand=demand.brand, roster_date=day, shift_name="Day",
            processes=[RosterEntryProcess(process_id=demand.process_id)],
        ))
    session.commit()
    result = validate_saved_roster(session, 2026, 12)
    boundary = [f for f in result.findings if f.crosses_month_boundary]
    assert {f.code for f in boundary} == {"weekly_limit", "consecutive_limit"}
    assert {f.day for f in boundary} == {date(2026, 12, 1), date(2026, 12, 31)}
    assert all(f.employee_id == worker.id and f.window_start < f.window_end for f in boundary)
