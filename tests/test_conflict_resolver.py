from datetime import date

import pytest
from sqlalchemy import select

from database import LeaveRequest, RosterEntry, RosterEntryProcess, WeeklyOffPreference
from engine.conflict_resolver import apply_replacement, recommend_replacements
from engine.scheduler import save_roster
from engine.validator import validate_saved_roster
from test_scheduler import december, employee, qualify, rule, session


MONDAY = date(2026, 12, 7)


def leave(session, worker, day=MONDAY):
    session.add(LeaveRequest(employee=worker, start_date=day, end_date=day,
                             leave_type="annual", status="approved", reason="Test"))


def allocate(session, worker, demand, day=MONDAY):
    session.add(RosterEntry(employee=worker, brand=demand.brand, roster_date=day,
                            shift_name=demand.shift_name,
                            processes=[RosterEntryProcess(process_id=demand.process_id)]))


def monday_gap(report, demand):
    return next(gap for gap in report.gaps if gap.requirement.day == MONDAY
                and gap.requirement.process_id == demand.process_id)


def test_late_leave_creates_two_gaps_and_replacement_restores_full_coverage(session):
    original = employee(session)
    replacement = employee(session, "B")
    unavailable = employee(session, "C")
    demands = (rule(session), rule(session, "Email"))
    for demand in demands:
        qualify(session, original, demand, end=None)
    preview = december(session)
    session.rollback()
    save_roster(preview, engine=session.bind)

    for demand in demands:
        qualify(session, replacement, demand, end=None)
        qualify(session, unavailable, demand, end=None)
    leave(session, original)
    leave(session, unavailable)
    session.commit()
    broken = validate_saved_roster(session, 2026, 12)
    assert any(f.code == "approved_leave" and f.employee_id == original.id for f in broken.findings)
    assert broken.covered_staff == 6 and broken.required_staff == 8

    report = recommend_replacements(session, 2026, 12)
    assert len(report.gaps) == 2
    gap = monday_gap(report, demands[0])
    assert [option.employee_code for option in gap.options] == ["B"]
    option = gap.options[0]
    assert option.add[0].process_ids == tuple(demand.process_id for demand in demands)
    assert option.remove[0].employee_id == original.id
    with pytest.raises(PermissionError):
        apply_replacement(report, gap, option, engine=session.bind)
    assert session.scalar(select(RosterEntry.employee_id).where(RosterEntry.roster_date == MONDAY)) == original.id
    session.rollback()

    apply_replacement(report, gap, option, approved=True, engine=session.bind)
    repaired = validate_saved_roster(session, 2026, 12)
    assert repaired.is_valid and repaired.fully_staffed and repaired.covered_staff == 8
    assert session.scalar(select(RosterEntry.employee_id).where(RosterEntry.roster_date == MONDAY)) == replacement.id
    session.rollback()
    with pytest.raises(ValueError, match="roster changed"):
        apply_replacement(report, gap, option, approved=True, engine=session.bind)


def test_reassignment_preserves_source_staffing_and_ranks_preferences(session):
    busy = employee(session, "Busy")
    spare = employee(session, "Spare")
    backfill = employee(session, "Backfill")
    prefers_off = employee(session, "PrefersOff")
    source = rule(session, "Source", days=(0, 1))
    target = rule(session, "Target", brand_name="Other", shift="Evening")
    for worker in (busy, spare, prefers_off):
        qualify(session, worker, target, end=None)
    for worker in (busy, spare, backfill):
        qualify(session, worker, source, end=None)
    allocate(session, busy, source)
    allocate(session, spare, source)
    allocate(session, backfill, source, day=date(2026, 12, 8))
    session.add(WeeklyOffPreference(employee=prefers_off, weekday=0, priority=1))
    session.commit()

    report = recommend_replacements(session, 2026, 12)
    gap = monday_gap(report, target)
    assert [option.employee_code for option in gap.options] == ["Busy", "Spare", "PrefersOff"]
    option = gap.options[0]
    assert option.strategy == "reassign" and option.remove[0].brand_id == source.brand_id
    session.rollback()
    apply_replacement(report, gap, option, approved=True, engine=session.bind)
    rows = list(session.scalars(select(RosterEntry).where(RosterEntry.roster_date == MONDAY)))
    assert len(rows) == 2
    assert {(row.employee_id, row.brand_id) for row in rows} == {
        (busy.id, target.brand_id), (spare.id, source.brand_id),
    }
    assert validate_saved_roster(session, 2026, 12).is_valid


def test_replacements_never_double_book_or_worsen_another_shortage(session):
    worker = employee(session)
    source = rule(session, "Source", minimum=2)
    target = rule(session, "Target", brand_name="Other")
    qualify(session, worker, source, end=None)
    qualify(session, worker, target, end=None)
    allocate(session, worker, source)
    session.commit()
    report = recommend_replacements(session, 2026, 12)
    assert not monday_gap(report, source).options
    gap = monday_gap(report, target)
    assert not gap.options and "No qualified replacement" in gap.explanation


@pytest.mark.parametrize(("weekly", "consecutive"), [(1, 7), (7, 1)])
def test_replacement_work_limits_include_prior_month(session, weekly, consecutive):
    worker = employee(session, weekly=weekly, consecutive=consecutive)
    demand = rule(session, days=range(7))
    qualify(session, worker, demand, start=date(2026, 11, 1), end=None)
    allocate(session, worker, demand, day=date(2026, 11, 30))
    session.commit()
    report = recommend_replacements(session, 2026, 12)
    first = next(gap for gap in report.gaps if gap.requirement.day == date(2026, 12, 1))
    assert not first.options and "No qualified replacement" in first.explanation
    assert monday_gap(report, demand).options


def test_revalidate_replacement_when_leave_is_added_after_approval_preview(session):
    worker = employee(session)
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    session.commit()
    report = recommend_replacements(session, 2026, 12)
    gap = monday_gap(report, demand)
    leave(session, worker)
    session.commit()
    with pytest.raises(ValueError, match="approved leave"):
        apply_replacement(report, gap, gap.options[0], approved=True, engine=session.bind)
    assert session.scalar(select(RosterEntry)) is None


def test_extend_existing_shift_to_cover_another_process(session):
    worker = employee(session)
    first = rule(session)
    second = rule(session, "Email")
    qualify(session, worker, first, end=None)
    qualify(session, worker, second, end=None)
    allocate(session, worker, first)
    session.commit()
    report = recommend_replacements(session, 2026, 12)
    gap = monday_gap(report, second)
    option = gap.options[0]
    assert option.strategy == "extend_coverage"
    session.rollback()
    apply_replacement(report, gap, option, approved=True, engine=session.bind)
    rows = list(session.scalars(select(RosterEntry)))
    assert len(rows) == 1
    assert {link.process_id for link in rows[0].processes} == {first.process_id, second.process_id}
