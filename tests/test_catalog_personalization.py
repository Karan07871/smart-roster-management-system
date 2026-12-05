"""Verify both catalog identities and safe in-place rollout."""

import sqlite3
from contextlib import closing

import pytest

from data.catalog_names import BRAND_NAMES, POD_NAMES
from data.update_employee_names import update_demo_names
from workforce_ui.bootstrap import create_demo_engine


def _workspace(path):
    engine = create_demo_engine()
    try:
        with engine.connect() as connection, closing(sqlite3.connect(path)) as db:
            connection.connection.driver_connection.backup(db)
    finally:
        engine.dispose()


def test_fresh_demo_catalog_matches_approved_ids(tmp_path):
    path = tmp_path / "workspace.db"
    _workspace(path)
    with closing(sqlite3.connect(path)) as db:
        assert dict(db.execute("SELECT id, name FROM brands")) == {
            row_id: current for row_id, (_, current) in BRAND_NAMES.items()
        }
        assert dict(db.execute("SELECT id, name FROM pods")) == {
            row_id: current for row_id, (_, current) in POD_NAMES.items()
        }
    assert update_demo_names(path, apply=True) == ((), None)


def test_combined_rename_preview_preserves_brand_and_pod_links(tmp_path):
    path = tmp_path / "workspace.db"
    _workspace(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE employees SET full_name='Previous name' WHERE employee_code='EMP015'")
        db.execute("UPDATE brands SET name=? WHERE id=11", (BRAND_NAMES[11][0],))
        db.execute("UPDATE pods SET name=? WHERE id=3", (POD_NAMES[3][0],))
        prior = tuple(db.iterdump())
    changes, backup = update_demo_names(path)
    assert backup is None
    assert [(item.table, item.key, item.old_name, item.new_name) for item in changes] == [
        ("employees", "EMP015", "Previous name", "Riya Fernandes"),
        ("brands", "11", "CopperKettle Kitchen", "RasoiCraft"),
        ("pods", "3", "Apex Fulfillment", "Apex Operations"),
    ]
    with closing(sqlite3.connect(path)) as db:
        assert tuple(db.iterdump()) == prior
    applied, backup = update_demo_names(path, apply=True)
    assert applied == changes and backup is not None
    with closing(sqlite3.connect(backup)) as saved, closing(sqlite3.connect(path)) as db:
        assert tuple(saved.iterdump()) == prior
        assert set(prior) - set(db.iterdump()) == {
            line for line in prior if line.startswith(('INSERT INTO "employees" VALUES(15,',
                                                        'INSERT INTO "brands" VALUES(11,',
                                                        'INSERT INTO "pods" VALUES(3,'))
        }
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert update_demo_names(path, apply=True) == ((), None)


def test_catalog_destination_collision_is_rejected_without_changes(tmp_path):
    path = tmp_path / "workspace.db"
    _workspace(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE brands SET name=? WHERE id=11", (BRAND_NAMES[11][0],))
        db.execute("INSERT INTO brands(name,pod_id) VALUES ('rasoicraft',3)")
        prior = tuple(db.iterdump())
    with pytest.raises(ValueError, match="already belongs"):
        update_demo_names(path, apply=True)
    with closing(sqlite3.connect(path)) as db:
        assert tuple(db.iterdump()) == prior
    assert not list(tmp_path.glob("*-before-demo-names-*.db"))


def test_failed_catalog_write_rolls_back_earlier_employee_write(tmp_path):
    path = tmp_path / "workspace.db"
    _workspace(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE employees SET full_name='Previous name' WHERE employee_code='EMP015'")
        db.execute("UPDATE brands SET name=? WHERE id=11", (BRAND_NAMES[11][0],))
        db.execute("""CREATE TRIGGER reject_rename BEFORE UPDATE ON brands
                    BEGIN SELECT RAISE(ABORT, 'test rejection'); END""")
        prior = tuple(db.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="test rejection"):
        update_demo_names(path, apply=True)
    with closing(sqlite3.connect(path)) as db:
        assert tuple(db.iterdump()) == prior
    assert len(list(tmp_path.glob("*-before-demo-names-*.db"))) == 1
