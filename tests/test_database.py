"""Tests for database creation and the sample seed.

Each test uses a temporary SQLite file. The project roster.db is not opened.
"""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from config import build_sqlite_url, get_database_url
from data.seed_data import seed_database
from database import (
    Brand,
    Employee,
    EmployeeAssignment,
    Pod,
    Process,
    RosterEntry,
    dispose_engine,
    get_engine,
    get_session_factory,
    init_db,
)

EXPECTED_TABLES = {
    "pods",
    "employees",
    "processes",
    "brands",
    "brand_process_rules",
    "employee_assignments",
    "weekly_off_preferences",
    "holidays",
    "leave_requests",
    "comp_offs",
    "roster_entries",
    "roster_entry_processes",
}


@pytest.fixture
def session(tmp_path):
    """Open a session on a throwaway database and close it after the test."""
    engine = get_engine(build_sqlite_url(tmp_path / "test_roster.db"))
    init_db(engine)
    db_session = get_session_factory(engine)()
    try:
        yield db_session
    finally:
        db_session.close()
        dispose_engine(engine)


@pytest.fixture
def seeded_session(session):
    """Load the sample once and commit it."""
    seed_database(session)
    session.commit()
    return session


def _resource_counts(db_session) -> list[int]:
    """Distinct employees per brand. Brands with nobody assigned are absent."""
    stmt = (
        select(func.count(func.distinct(EmployeeAssignment.employee_id)))
        .group_by(EmployeeAssignment.brand_id)
    )
    return list(db_session.scalars(stmt))


def _table_counts(db_session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table_name in sorted(EXPECTED_TABLES):
        counts[table_name] = db_session.scalar(text(f"SELECT COUNT(*) FROM {table_name}"))
    return counts


def test_database_url_defaults_to_project_roster_file(monkeypatch):
    monkeypatch.delenv("ROSTER_DATABASE_URL", raising=False)
    url = get_database_url()
    assert url.startswith("sqlite:///")
    assert url.endswith("/roster.db")


def test_database_url_can_be_overridden(monkeypatch):
    monkeypatch.setenv("ROSTER_DATABASE_URL", "sqlite:///C:/temp/other-roster.db")
    assert get_database_url() == "sqlite:///C:/temp/other-roster.db"


def test_tables_are_created(session):
    names = set(session.scalars(text("SELECT name FROM sqlite_master WHERE type = 'table'")))
    assert EXPECTED_TABLES <= names


def test_sqlite_foreign_keys_are_enforced(session):
    # PRAGMA foreign_keys is 1 only when the connect listener turned checks on.
    assert session.scalar(text("PRAGMA foreign_keys")) == 1


def test_employee_pod_must_exist(session):
    session.add(
        Employee(
            employee_code="EMP999",
            full_name="Missing Pod",
            email="missing.pod@datastraw.example",
            pod_id=99999,
            is_active=True,
            max_work_days_per_week=5,
            max_consecutive_work_days=5,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()


def test_seed_is_idempotent(session):
    seed_database(session)
    session.commit()
    first_counts = _table_counts(session)
    first_leads = session.execute(
        select(Pod.name, Employee.employee_code).join(Employee, Pod.pod_lead_id == Employee.id)
    ).all()

    seed_database(session)
    session.commit()
    second_counts = _table_counts(session)
    second_leads = session.execute(
        select(Pod.name, Employee.employee_code).join(Employee, Pod.pod_lead_id == Employee.id)
    ).all()

    assert first_counts == second_counts
    assert sorted(first_leads) == sorted(second_leads)
    assert first_counts["employees"] == 30
    assert first_counts["roster_entries"] == 0


def test_exactly_30_employees(seeded_session):
    assert seeded_session.scalar(select(func.count()).select_from(Employee)) == 30


def test_exactly_25_brands(seeded_session):
    assert seeded_session.scalar(select(func.count()).select_from(Brand)) == 25


def test_exactly_5_pods(seeded_session):
    assert seeded_session.scalar(select(func.count()).select_from(Pod)) == 5


def test_exactly_5_processes(seeded_session):
    names = set(seeded_session.scalars(select(Process.name)))
    assert names == {
        "Customer Support",
        "Email Support",
        "Order Processing",
        "Quality Assurance",
        "Social Media",
    }


def test_20_single_resource_brands(seeded_session):
    counts = _resource_counts(seeded_session)
    assert sum(1 for count in counts if count == 1) == 20


def test_5_multi_resource_brands(seeded_session):
    counts = _resource_counts(seeded_session)
    assert len(counts) == 25
    assert sum(1 for count in counts if count >= 2) == 5


def test_every_employee_has_an_assignment(seeded_session):
    employee_ids = set(seeded_session.scalars(select(Employee.id)))
    assigned_ids = set(seeded_session.scalars(select(EmployeeAssignment.employee_id).distinct()))
    assert employee_ids == assigned_ids
    assert len(employee_ids) == 30


def test_shared_process_on_multi_resource_brand(seeded_session):
    shared_count = seeded_session.scalar(
        select(func.count(func.distinct(EmployeeAssignment.employee_id)))
        .join(Brand, Brand.id == EmployeeAssignment.brand_id)
        .join(Process, Process.id == EmployeeAssignment.process_id)
        .where(Brand.name == "VedaBloom", Process.name == "Customer Support")
    )
    brand_people = seeded_session.scalar(
        select(func.count(func.distinct(EmployeeAssignment.employee_id)))
        .join(Brand, Brand.id == EmployeeAssignment.brand_id)
        .where(Brand.name == "VedaBloom")
    )
    assert shared_count >= 2
    assert brand_people >= 2


def test_each_pod_has_a_lead_from_the_same_pod(seeded_session):
    rows = seeded_session.execute(
        select(Pod.name, Employee.employee_code, Employee.pod_id, Pod.id).join(
            Employee, Pod.pod_lead_id == Employee.id
        )
    ).all()
    assert len(rows) == 5
    assert all(employee_pod_id == pod_id for _name, _code, employee_pod_id, pod_id in rows)


def test_employee_cannot_be_rostered_twice_on_the_same_date(seeded_session):
    employee = seeded_session.scalars(select(Employee)).first()
    brand = seeded_session.scalars(select(Brand)).first()
    assert employee is not None and brand is not None
    work_day = date(2026, 12, 7)
    seeded_session.add(
        RosterEntry(
            employee_id=employee.id,
            brand_id=brand.id,
            roster_date=work_day,
            shift_name="Day",
        )
    )
    seeded_session.commit()
    seeded_session.add(
        RosterEntry(
            employee_id=employee.id,
            brand_id=brand.id,
            roster_date=work_day,
            shift_name="Evening",
        )
    )
    with pytest.raises(IntegrityError):
        seeded_session.commit()
