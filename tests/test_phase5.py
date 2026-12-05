"""Regression coverage for protected approval, compensatory leave and demos."""

import csv
import io
from dataclasses import replace
from datetime import date

import pandas as pd
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database import CompOff, CompOffUse, Employee, RosterEntry, install_comp_off_schema
from engine.conflict_resolver import recommend_replacements
from engine.scheduler import Allocation, generate_roster, save_roster
from engine.validator import validate_saved_roster
from test_app import PERIOD, app_for, navigate, widget
from test_scheduler import employee, qualify, rule, session
from workforce_ui.bootstrap import create_demo_engine
from workforce_ui.common import csv_bytes
from workforce_ui.data import ManualChange, record_comp_off, review_manual, roster_snapshot, save_manual

DAY = date(2026, 12, 7)


def test_scheduler_refuses_stale_staffing_approval(session):
    worker = employee(session)
    demand = rule(session)
    qualify(session, worker, demand, end=None)
    session.commit()
    preview = generate_roster(session, 2026, 12)
    demand.minimum_staff = 2
    session.commit()
    with pytest.raises(ValueError, match="fresh preview"):
        save_roster(preview, engine=session.bind)
    assert session.scalar(select(func.count()).select_from(RosterEntry)) == 0


def test_manual_acknowledgement_refuses_changed_staffing_impact(session, monkeypatch):
    worker = employee(session)
    source = rule(session)
    target = rule(session, "Target", brand_name="Other")
    qualify(session, worker, source, end=None)
    qualify(session, worker, target, end=None)
    session.commit()
    monkeypatch.setenv("ROSTER_DATABASE_URL", str(session.bind.url))
    old = Allocation(DAY, worker.id, source.brand_id, "Day", (source.process_id,))
    proposed = Allocation(DAY, worker.id, target.brand_id, "Day", (target.process_id,))
    baseline, *_ = roster_snapshot(PERIOD)
    save_manual(PERIOD, ManualChange(baseline, None, old), approved=True)
    baseline, *_ = roster_snapshot(PERIOD)
    change = ManualChange(baseline, old, proposed)
    errors, gaps = review_manual(PERIOD, change)
    assert not errors and gaps
    reviewed = replace(change, reviewed_gaps=gaps)
    source.minimum_staff = 2
    session.commit()
    with pytest.raises(ValueError, match="staffing impact changed"):
        save_manual(PERIOD, reviewed, approved=True, accept_gaps=True)
    assert session.scalar(select(RosterEntry.brand_id)) == source.brand_id


def test_compensatory_leave_blocks_work_and_creates_replacement_gap(session, monkeypatch):
    install_comp_off_schema(session.bind)
    worker = employee(session)
    backup = employee(session, "B")
    target = rule(session)
    qualify(session, worker, target, end=None)
    credit = CompOff(employee=worker, comp_off_date=date(2026, 11, 1), status="approved")
    session.add(credit)
    session.commit()
    preview = generate_roster(session, 2026, 12)
    session.rollback()
    save_roster(preview, engine=session.bind)
    qualify(session, backup, target, end=None)
    session.commit()
    monkeypatch.setenv("ROSTER_DATABASE_URL", str(session.bind.url))
    with pytest.raises(PermissionError):
        record_comp_off(credit.id, DAY, approved=False)
    assert record_comp_off(credit.id, DAY, approved=True) == 1
    with pytest.raises(ValueError, match="already been used"):
        record_comp_off(credit.id, date(2026, 12, 8), approved=True)
    report = validate_saved_roster(session, 2026, 12)
    assert any(f.code == "compensatory_leave" and f.day == DAY for f in report.findings)
    replacement = next(g for g in recommend_replacements(session, 2026, 12).gaps if g.requirement.day == DAY)
    assert [o.employee_id for o in replacement.options] == [backup.id]
    assert session.get(CompOffUse, credit.id).taken_on == DAY
    assert session.get(CompOff, credit.id).comp_off_date == date(2026, 11, 1)


def test_demo_instances_start_seeded_and_remain_isolated():
    first = create_demo_engine()
    second = create_demo_engine()
    try:
        with Session(first) as left, Session(second) as right:
            assert left.scalar(select(func.count()).select_from(Employee)) == 30
            assert right.scalar(select(func.count()).select_from(Employee)) == 30
            left.get(Employee, 1).is_active = False
            left.commit()
            assert right.get(Employee, 1).is_active
    finally:
        first.dispose()
        second.dispose()


def test_compensatory_leave_ui_records_a_usage(session, monkeypatch):
    install_comp_off_schema(session.bind)
    worker = employee(session)
    credit = CompOff(employee=worker, comp_off_date=date(2026, 11, 1), status="approved")
    session.add(credit)
    session.commit()
    app = app_for(session, monkeypatch)
    navigate(app, "Leave management")
    widget(app.date_input, "Compensatory leave date").set_value(DAY)
    widget(app.checkbox, "I approve taking this earned credit on the selected date.").check()
    widget(app.button, "Save compensatory leave").click().run()
    assert not app.exception
    assert session.get(CompOffUse, credit.id).taken_on == DAY


def test_csv_preserves_unicode_and_escapes_formula_cells():
    original = pd.DataFrame([{"Employee": "Fernandes, Riya", "Brand": "  =2+2", "Process": "Révision\nPréparation"}])
    result = csv_bytes(original)
    assert result.startswith(b"\xef\xbb\xbf")
    assert list(csv.DictReader(io.StringIO(result.decode("utf-8-sig")))) == [{
        "Employee": "Fernandes, Riya", "Brand": "'  =2+2", "Process": "Révision\nPréparation",
    }]
