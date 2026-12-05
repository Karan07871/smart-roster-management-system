"""Exercise Streamlit routes and approval flows against temporary databases."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select
from streamlit.testing.v1 import AppTest

from database import Employee, EmployeeAssignment, LeaveRequest, RosterEntry, RosterEntryProcess
from engine.scheduler import Allocation, save_roster
from test_scheduler import december, employee, qualify, rule, session
from workforce_ui.common import Period
from workforce_ui.data import ManualChange, decide_leave, review_manual, roster_snapshot, save_manual

APP = Path(__file__).resolve().parents[1] / "app.py"
PERIOD = Period(2026, 12, "IN")


def widget(elements, label):
    return next(item for item in elements if item.label == label)


def app_for(session, monkeypatch):
    monkeypatch.setenv("ROSTER_DATABASE_URL", str(session.bind.url))
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    widget(app.number_input, "Year").set_value(2026)
    widget(app.selectbox, "Month").set_value(12)
    return app.run()


def navigate(app, page):
    widget(app.radio, "Workspace").set_value(page)
    app.run()
    assert not app.exception


@pytest.mark.parametrize("populated", [False, True])
def test_all_pages_render_with_empty_and_populated_database(session, monkeypatch, populated):
    if populated:
        worker = employee(session)
        demand = rule(session)
        qualify(session, worker, demand, end=None)
        session.commit()
    app = app_for(session, monkeypatch)
    assert not app.exception
    assert widget(app.metric, "Active employees").value == ("1" if populated else "0")
    for view in (
        "Employees and pods", "Brands and processes", "Assignments", "Working rules",
        "Leave management", "Roster planner", "Conflicts and validation",
    ):
        navigate(app, view)


def test_employee_form_creates_valid_record(session, monkeypatch):
    employee(session)
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Employees and pods")
    widget(app.text_input, "Employee code").set_value("B")
    widget(app.text_input, "Full name").set_value("Test Employee")
    widget(app.text_input, "Email").set_value("bad-email")
    widget(app.button, "Save employee").click().run()
    assert any("valid email" in item.value for item in app.error)
    widget(app.text_input, "Email").set_value("test@example.com")
    widget(app.button, "Save employee").click().run()
    assert not app.exception
    saved = session.scalar(select(Employee).where(Employee.employee_code == "B"))
    assert saved.full_name == "Test Employee"


def test_planner_keeps_preview_and_requires_approval(session, monkeypatch):
    worker = employee(session)
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Roster planner")
    widget(app.button, "Generate roster preview").click().run()
    assert not app.exception
    assert widget(app.button, "Save approved roster").disabled
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 0
    session.rollback()
    navigate(app, "Dashboard")
    widget(app.radio, "Coverage source").set_value("Unsaved preview").run()
    assert widget(app.metric, "Coverage").value == "100.0%"
    navigate(app, "Roster planner")
    widget(app.checkbox, "I approve saving these new allocations and accept the displayed staffing gaps.").check().run()
    widget(app.button, "Save approved roster").click().run()
    assert not app.exception
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 4


def test_manual_change_requires_approval_and_checks_staleness(session, monkeypatch):
    worker = employee(session)
    substitute = employee(session, "B")
    demand = rule(session)
    for person in (worker, substitute):
        qualify(session, person, demand, end=None)
    session.commit()
    monkeypatch.setenv("ROSTER_DATABASE_URL", str(session.bind.url))
    baseline, _, _, _, _ = roster_snapshot(PERIOD)
    row = Allocation(date(2026, 12, 7), worker.id, demand.brand_id, "Day", (demand.process_id,))
    change = ManualChange(baseline, None, row)
    assert review_manual(PERIOD, change) == ((), ())
    with pytest.raises(PermissionError):
        save_manual(PERIOD, change)
    save_manual(PERIOD, change, approved=True)
    with pytest.raises(ValueError, match="changed"):
        save_manual(PERIOD, change, approved=True)

    baseline, _, _, _, _ = roster_snapshot(PERIOD)
    invalid = ManualChange(baseline, None, row)
    assert "double_booking" in {finding.code for finding in review_manual(PERIOD, invalid)[0]}
    update = ManualChange(baseline, row, Allocation(
        row.day, substitute.id, row.brand_id, row.shift_name, row.process_ids,
    ))
    save_manual(PERIOD, update, approved=True)
    assert session.scalar(select(RosterEntry.employee_id)) == substitute.id


def test_manual_allocation_editor_reviews_before_saving(session, monkeypatch):
    worker = employee(session)
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Roster planner")
    widget(app.date_input, "Allocation date").set_value(date(2026, 12, 7)).run()
    widget(app.multiselect, "Processes covered").select(demand.process_id).run()
    widget(app.button, "Review manual change").click().run()
    assert not app.exception
    assert widget(app.button, "Save validated change").disabled
    widget(app.checkbox, "I approve this exact change to the saved roster.").check().run()
    widget(app.button, "Save validated change").click().run()
    assert not app.exception
    assert session.scalar(select(RosterEntry.employee_id)) == worker.id


def test_approving_leave_surfaces_conflict_and_ui_applies_replacement(session, monkeypatch):
    worker = employee(session)
    backup = employee(session, "B")
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    generated = december(session)
    session.rollback()
    save_roster(generated, engine=session.bind)
    qualify(session, backup, demand, end=None)
    day = date(2026, 12, 7)
    request = LeaveRequest(employee=worker, start_date=day, end_date=day,
                           leave_type="annual", status="pending", reason="Test request")
    session.add(request)
    session.commit()
    app = app_for(session, monkeypatch)
    assert decide_leave(request.id, "approved", "IN") == 1
    navigate(app, "Conflicts and validation")
    assert widget(app.metric, "Hard errors").value == "1"
    widget(app.button, "Find replacements").click().run()
    assert not app.exception
    assert widget(app.button, "Apply approved replacement").disabled
    widget(app.checkbox, "I approve applying the displayed replacement.").check().run()
    widget(app.button, "Apply approved replacement").click().run()
    assert not app.exception
    assert widget(app.metric, "Hard errors").value == "0"
    assert session.scalar(select(RosterEntry.employee_id).where(RosterEntry.roster_date == day)) == backup.id


def test_reopen_expired_assignment_and_apply_replacement(session, monkeypatch):
    original = employee(session, "Original")
    backup = employee(session, "Backup")
    target = rule(session, "Order Processing", brand_name="Target", days=(5,))
    regular = rule(session, "Email Support", brand_name="Regular")
    target_day = date(2026, 12, 5)
    later_day = date(2026, 12, 7)
    qualify(session, original, target, end=None)
    qualify(session, backup, target, start=target_day, end=target_day)
    qualify(session, backup, regular, end=target_day)
    session.add_all([
        LeaveRequest(employee=original, start_date=target_day, end_date=target_day,
                     leave_type="annual", status="approved", reason="Test request"),
        RosterEntry(employee=original, brand=target.brand, roster_date=target_day, shift_name="Day",
                    processes=[RosterEntryProcess(process_id=target.process_id)]),
        RosterEntry(employee=backup, brand=regular.brand, roster_date=later_day, shift_name="Day",
                    processes=[RosterEntryProcess(process_id=regular.process_id)]),
    ])
    session.commit()
    regular_id = session.scalar(select(EmployeeAssignment.id).where(
        EmployeeAssignment.employee_id == backup.id, EmployeeAssignment.brand_id == regular.brand_id,
    ))
    session.rollback()
    app = app_for(session, monkeypatch)
    navigate(app, "Conflicts and validation")
    widget(app.date_input, "Finding date").set_value(target_day).run()
    widget(app.button, "Find replacements").click().run()
    assert any("2026-12-07" in item.value and "Regular" in item.value for item in app.warning)

    navigate(app, "Assignments")
    widget(app.selectbox, "Assignment to edit").set_value(regular_id).run()
    assert widget(app.date_input, "Effective through").value == target_day
    widget(app.checkbox, "Open-ended assignment").check().run()
    assert not any(item.label == "Effective through" for item in app.date_input)
    widget(app.button, "Save assignment").click().run()
    assert not app.exception
    assert session.get(EmployeeAssignment, regular_id).effective_to is None
    session.rollback()

    navigate(app, "Conflicts and validation")
    widget(app.date_input, "Finding date").set_value(target_day).run()
    widget(app.button, "Find replacements").click().run()
    assert not app.exception
    assert widget(app.selectbox, "Replacement option").value.employee_id == backup.id
    assert widget(app.button, "Apply approved replacement").disabled
    widget(app.checkbox, "I approve applying the displayed replacement.").check().run()
    widget(app.button, "Apply approved replacement").click().run()
    assert not app.exception
    assert widget(app.metric, "Hard errors").value == "0"
    assert session.scalar(select(RosterEntry.employee_id).where(RosterEntry.roster_date == target_day)) == backup.id
