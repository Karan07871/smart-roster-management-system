"""Exercise date-specific demand and the stakeholder roster views."""

from datetime import date
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import inspect, select
from streamlit.testing.v1 import AppTest

from database import Holiday, Pod, RosterEntry, RosterEntryProcess, StaffingOverride, install_staffing_override_schema
from engine.conflict_resolver import recommend_replacements
from engine.scenarios import DemandChange, Scenario, run_scenario
from engine.scheduler import generate_roster, save_roster
from engine.validator import validate_preview
from engine.workforce import risk_radar, workforce
from engine.workforce_report import management_workbook
from test_app import APP, PERIOD, app_for, navigate, widget
from test_scheduler import employee, qualify, rule, session
from workforce_ui.data import directory, using_engine


MONDAY = date(2026, 12, 7)
HOLIDAY = date(2026, 12, 25)


def test_staffing_precedence_calendar_and_validator(session):
    install_staffing_override_schema(session.bind)
    person = employee(session)
    open_rule = rule(session, "Open", days=(0, 4), minimum=1, holiday_policy="work")
    closed_rule = rule(session, "Closed", days=(0, 4), minimum=1)
    qualify(session, person, open_rule, end=None)
    session.add_all([
        Holiday(holiday_date=HOLIDAY, name="Christmas", region="IN"),
        StaffingOverride(rule_id=open_rule.id, weekday=0, minimum_staff=2),
        StaffingOverride(rule_id=open_rule.id, weekday=4, minimum_staff=3),
        StaffingOverride(rule_id=open_rule.id, specific_date=HOLIDAY, minimum_staff=4),
        StaffingOverride(rule_id=open_rule.id, specific_date=date(2026, 12, 6), minimum_staff=9),
        StaffingOverride(rule_id=closed_rule.id, specific_date=HOLIDAY, minimum_staff=9),
    ])
    session.commit()
    schedule = generate_roster(session, 2026, 12)
    demands = {(n.day, n.process_name): n.minimum_staff for n in schedule.reviewed_demand}
    assert demands[MONDAY, "Open"] == 2
    assert demands[date(2026, 12, 18), "Open"] == 3
    assert demands[HOLIDAY, "Open"] == 4
    assert demands[MONDAY, "Closed"] == 1
    assert (HOLIDAY, "Closed") not in demands
    assert (date(2026, 12, 6), "Open") not in demands
    report = validate_preview(session, schedule)
    assert report.is_valid
    assert {(f.day, f.process_id, f.required_staff, f.assigned_staff) for f in report.findings
            if f.code == "staffing_shortage"} == {
        (s.requirement.day, s.requirement.process_id, s.requirement.minimum_staff, s.assigned_staff)
        for s in schedule.shortages
    }


def test_effective_minimum_drives_replacements_and_stale_previews(session):
    first, backup = employee(session), employee(session, "B")
    target = rule(session)
    qualify(session, first, target, end=None)
    qualify(session, backup, target, start=MONDAY, end=MONDAY)
    session.add(RosterEntry(employee_id=first.id, brand_id=target.brand_id, roster_date=MONDAY,
                            shift_name="Day", processes=[RosterEntryProcess(process_id=target.process_id)]))
    session.commit()
    preview = generate_roster(session, 2026, 12)
    session.rollback()
    install_staffing_override_schema(session.bind)
    session.add(StaffingOverride(rule_id=target.id, specific_date=MONDAY, minimum_staff=2))
    session.commit()
    assert not validate_preview(session, preview).is_valid
    session.rollback()
    with pytest.raises(ValueError, match="Staffing demand"):
        save_roster(preview, engine=session.bind)
    report = recommend_replacements(session, 2026, 12)
    gap = next(gap for gap in report.gaps if gap.requirement.day == MONDAY)
    assert gap.requirement.minimum_staff == 2
    assert gap.missing_staff == 1
    assert [option.employee_id for option in gap.options] == [backup.id]


def test_simulation_risk_and_workbook_share_effective_demand(session):
    install_staffing_override_schema(session.bind)
    person = employee(session)
    target = rule(session)
    qualify(session, person, target, end=None)
    override = StaffingOverride(rule_id=target.id, specific_date=MONDAY, minimum_staff=3)
    session.add(override)
    session.commit()
    impact = run_scenario(session.bind, 2026, 12, "IN",
                          Scenario(demand=(DemandChange(target.brand_id, target.process_id, 1),)))
    assert next(n.minimum_staff for n in impact.baseline.requirements if n.day == MONDAY) == 3
    assert next(n.minimum_staff for n in impact.simulated.requirements if n.day == MONDAY) == 4
    session.refresh(override)
    assert override.minimum_staff == 3 and target.minimum_staff == 1
    plan = workforce(session, 2026, 12, "IN")
    risks = risk_radar(plan, as_of=MONDAY)
    assert any(risk.severity == "critical" and risk.minimum == 3 for risk in risks)
    with using_engine(session.bind):
        workbook = load_workbook(BytesIO(management_workbook(plan, directory(), PERIOD, risks, synthetic=True)))
    assert any(row[0].date() == MONDAY and row[4:] == (3, 0, 3)
               for row in workbook["Staffing Shortages"].iter_rows(min_row=4, values_only=True))


def test_staffing_migration_is_additive_and_idempotent(session):
    person = employee(session)
    rule(session)
    session.commit()
    tables = set(inspect(session.bind).get_table_names())
    assert "staffing_overrides" not in tables
    for _ in range(2):
        install_staffing_override_schema(session.bind)
    assert set(inspect(session.bind).get_table_names()) == tables | {"staffing_overrides"}
    assert session.execute(select(StaffingOverride)).all() == []
    assert person.full_name == "A"


def test_home_pod_and_employee_holiday_calendar_with_cross_pod_work(session, monkeypatch):
    person = employee(session)
    person.pod.pod_lead_id = person.id
    operational = Pod(name="Operational pod")
    session.add(operational)
    target = rule(session, days=(4,), holiday_policy="work")
    target.brand.pod = operational
    qualify(session, person, target, end=None)
    session.add_all([
        Holiday(holiday_date=HOLIDAY, name="Christmas", region="IN"),
        RosterEntry(employee_id=person.id, brand_id=target.brand_id, roster_date=HOLIDAY,
                    shift_name="Day", processes=[RosterEntryProcess(process_id=target.process_id)]),
    ])
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Roster planner")
    widget(app.selectbox, "View by").set_value("Employee home pod").run()
    widget(app.selectbox, "Select employee home pod").set_value(person.pod_id).run()
    assert any("Pod lead: A (A)" in item.value for item in app.caption)
    assert any({"Home pod", "Brand pod"} <= set(frame.value.columns)
               and "Operational pod" in frame.value["Brand pod"].values for frame in app.dataframe)
    widget(app.selectbox, "View by").set_value("Employee").run()
    widget(app.radio, "Layout").set_value("Calendar matrix").run()
    assert not app.exception
    assert any("Public holiday" in item.proto.body and "class='working' " in item.proto.body
               for item in app.get("html"))
    widget(app.selectbox, "View by").set_value("Brand").run()
    assert any({"Required", "Covered", "Uncovered"} <= set(frame.value.columns) for frame in app.dataframe)
    assert any(item.proto.label == "Download daily staffing CSV" for item in app.get("download_button"))


def test_all_eleven_demo_routes_and_staffing_override_form(monkeypatch):
    monkeypatch.setenv("SMARTROSTER_MODE", "demo")
    app = AppTest.from_file(str(APP), default_timeout=30).run()
    assert not app.exception
    menu = widget(app.radio, "Workspace")
    assert len(menu.options) == 11
    for target in ("Employees and pods", "Brands and processes", "Assignments", "Working rules",
                   "Leave management", "Roster planner", "Conflicts and validation", "Workforce analytics",
                   "Risk radar", "Scenario simulator"):
        navigate(app, target)
    navigate(app, "Working rules")
    widget(app.selectbox, "Override weekday").set_value(5).run()
    widget(app.number_input, "Override minimum staff").set_value(3)
    widget(app.button, "Save staffing override").click().run()
    assert not app.exception
    assert any("Staffing override saved" in item.value for item in app.success)
    assert widget(app.button, "Remove staffing override").disabled
    widget(app.checkbox, "Confirm removal of this override").check().run()
    widget(app.button, "Remove staffing override").click().run()
    assert not app.exception
    assert any("Staffing override removed" in item.value for item in app.success)
