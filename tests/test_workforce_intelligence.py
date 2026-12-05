from datetime import date
from io import BytesIO

from openpyxl import load_workbook
from database import RosterEntry, RosterEntryProcess, WeeklyOffPreference
from engine.workforce_report import management_workbook
from engine.workforce import backup_candidates, explain_requirement, recommended_actions, risk_radar, utilization, workforce
from test_scheduler import employee, qualify, rule, session
from test_app import PERIOD, app_for, navigate, widget
from workforce_ui.data import directory, using_engine


def test_proven_risks_use_daily_and_weekly_eligible_capacity(session):
    person = employee(session, weekly=5)
    need = rule(session, days=range(7))
    empty = rule(session, "Uncovered", brand_name="Other")
    qualify(session, person, need, end=None)
    session.commit()
    risks = risk_radar(workforce(session, 2026, 12, "IN"), as_of=date(2026, 12, 1))
    assert any(r.category == "Weekly qualified capacity" and r.confidence == "Proven shortfall"
               and "7 positions" in r.evidence for r in risks)
    assert any(r.brand_id == empty.brand_id and r.eligible == 0 and r.severity == "critical" for r in risks)
    assert recommended_actions(risks)[0]["Approval required"] == "Yes"


def test_training_is_separate_from_qualification_and_preference_fairness(session):
    person = employee(session)
    backup = employee(session, "B")
    need = rule(session, days=range(7))
    qualify(session, person, need, end=None)
    day = date(2026, 12, 6)
    session.add_all([
        WeeklyOffPreference(employee_id=person.id, weekday=6, priority=1),
        RosterEntry(employee_id=person.id, roster_date=day, brand_id=need.brand_id, shift_name="Day",
                    processes=[RosterEntryProcess(process_id=need.process_id)]),
    ])
    session.commit()
    plan = workforce(session, 2026, 12, "IN")
    dated = next(row for row in plan.inputs.demand if row.day == day)
    assert backup_candidates(plan, dated) == [{
        "employee_id": backup.id, "Employee": backup.full_name, "Coverage dependency": person.full_name,
        "Qualification": "Training and authorization required", "Same pod": True,
        "Other effective qualifications for process": 0, "Monthly worked days": 0,
        "Potential": "One position on this date if staffing remains short; verify in a scenario.",
    }]
    assert plan.inputs.candidates[dated] == {person.id}
    evidence = explain_requirement(plan, dated)[0]
    assert evidence["Status"] == "Assigned" and evidence["Preferred off"]
    fairness = next(row for row in utilization(plan) if row["employee_id"] == person.id)
    assert fairness["Worked days"] == fairness["Sunday allocations"] == fairness["Preference violations"] == 1
    assert fairness["Utilization"] == 1 / fairness["Theoretical capacity"]


def test_utilization_subtracts_approved_leave_and_boundary_commitments(session):
    from database import LeaveRequest
    person = employee(session, weekly=2)
    need = rule(session, days=range(7))
    qualify(session, person, need, end=None)
    session.add_all([
        RosterEntry(employee_id=person.id, roster_date=date(2026, 11, 30), brand_id=need.brand_id,
                    shift_name="Day", processes=[RosterEntryProcess(process_id=need.process_id)]),
        LeaveRequest(employee_id=person.id, start_date=date(2026, 12, 1), end_date=date(2026, 12, 6),
                     status="approved", leave_type="Annual", reason="Test"),
    ])
    session.commit()
    record = utilization(workforce(session, 2026, 12, "IN"))[0]
    assert record["Worked days"] == 0 and record["Approved leave days"] == 6
    assert record["Theoretical capacity"] == 8


def test_excel_snapshot_has_seven_sheets_and_literal_untrusted_cells(session):
    person = employee(session)
    person.full_name = "=2+2"
    need = rule(session)
    qualify(session, person, need, end=None)
    session.add(RosterEntry(employee_id=person.id, brand_id=need.brand_id, roster_date=date(2026,12,7),
                            shift_name="Day", processes=[RosterEntryProcess(process_id=need.process_id)]))
    session.commit()
    plan = workforce(session, 2026, 12, "IN")
    with using_engine(session.bind):
        content = management_workbook(plan, directory(), PERIOD, risk_radar(plan, as_of=date(2026,12,1)), synthetic=True)
    book = load_workbook(BytesIO(content))
    assert book.sheetnames == ["Executive Summary", "Monthly Roster", "Staffing Shortages", "Employee Utilization",
                               "Fairness Metrics", "Brand Risk Analysis", "Recommended Actions"]
    assert book["Monthly Roster"]["B4"].value == "=2+2 (A)" and book["Monthly Roster"]["B4"].data_type == "s"
    assert book["Employee Utilization"]["B4"].value == "=2+2" and book["Employee Utilization"]["B4"].data_type == "s"
    assert "Synthetic demonstration data" in book["Executive Summary"]["A2"].value
    assert book["Executive Summary"]["B6"].value == 1
    assert book["Staffing Shortages"].freeze_panes == "A4"
    assert len(book["Staffing Shortages"].conditional_formatting) == 1


def test_intelligence_pages_and_scenario_form(session, monkeypatch):
    person = employee(session)
    need = rule(session)
    qualify(session, person, need, end=None)
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Risk radar")
    navigate(app, "Workforce analytics")
    widget(app.button, "Prepare Excel report").click().run()
    assert not app.exception
    assert app.get("download_button")
    navigate(app, "Scenario simulator")
    widget(app.number_input, "Additional staff per operating day").set_value(1)
    widget(app.button, "Add rule change").click().run()
    widget(app.button, "Run simulation").click().run()
    assert not app.exception
    assert any("Scenario solve" in item.value.to_string() for item in app.dataframe)
    widget(app.button, "Reset scenario").click().run()
    assert widget(app.button, "Run simulation").disabled
