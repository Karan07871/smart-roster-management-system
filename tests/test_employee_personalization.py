"""Tests for demo personalization and the opt-in SQLite update."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from data.seed_data import EMPLOYEES, synthetic_email
from data.update_employee_names import update_employee_names
from database import Employee
from workforce_ui.bootstrap import create_demo_engine


def test_fresh_demo_has_all_rosteriq_identities():
    engine = create_demo_engine()
    try:
        with Session(engine) as session:
            rows = list(session.execute(select(Employee.employee_code, Employee.full_name, Employee.email)))
            assert len(rows) == 30
            assert {(code, name, email) for code, name, email in rows} == {
                (code, name, synthetic_email(name)) for code, name, *_ in EMPLOYEES
            }
            identities = {code: (name, email) for code, name, email in rows}
            assert identities["EMP013"] == ("Meera Iyer", "meera.iyer@example.com")
            assert identities["EMP015"] == ("Riya Fernandes", "riya.fernandes@example.com")
    finally:
        engine.dispose()


def _copy_with_legacy_identity(path: Path, email: str) -> None:
    engine = create_demo_engine()
    try:
        with engine.connect() as connection, closing(sqlite3.connect(path)) as copy:
            connection.connection.driver_connection.backup(copy)
        with closing(sqlite3.connect(path)) as copy, copy:
            copy.execute("UPDATE employees SET full_name=?, email=? WHERE employee_code=?",
                         ("Legacy name", email, "EMP015"))
    finally:
        engine.dispose()


def test_employee_name_update_backs_up_and_is_idempotent(tmp_path):
    path = tmp_path / "workspace.db"
    _copy_with_legacy_identity(path, "legacy.name@datastraw.example")
    with closing(sqlite3.connect(path)) as db:
        before = tuple(db.iterdump())
    assert update_employee_names(path) == (1, None)
    count, backup = update_employee_names(path, apply=True)
    assert count == 1 and backup is not None
    with closing(sqlite3.connect(backup)) as saved, closing(sqlite3.connect(path)) as current:
        assert tuple(saved.iterdump()) == before
        assert current.execute("SELECT id, full_name, email FROM employees WHERE employee_code='EMP015'").fetchone() == (
            15, "Riya Fernandes", "riya.fernandes@example.com",
        )
        after = tuple(current.iterdump())
    assert {line for line in before if line not in after} == {
        line for line in before if line.startswith('INSERT INTO "employees" VALUES(15,')
    }
    assert len(set(after) - set(before)) == 1
    assert update_employee_names(path, apply=True) == (0, None)


def test_employee_name_update_refuses_non_demo_email(tmp_path):
    path = tmp_path / "workspace.db"
    _copy_with_legacy_identity(path, "legacy.name@company.test")
    with pytest.raises(ValueError, match="outside the recognized synthetic domains"):
        update_employee_names(path, apply=True)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT email FROM employees WHERE employee_code='EMP015'").fetchone() == (
            "legacy.name@company.test",
        )
