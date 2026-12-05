"""Preview or update synthetic employee, brand, and pod names in place."""

from __future__ import annotations

import argparse
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from data.catalog_names import BRAND_NAMES, POD_NAMES
from data.seed_data import EMPLOYEES, synthetic_email


@dataclass(frozen=True)
class NameChange:
    table: str
    row_id: int
    key: str
    old_name: str
    new_name: str
    old_email: str | None = None
    new_email: str | None = None


def _connect(path: Path, mode: str) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True)


def _check_integrity(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite quick_check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("SQLite foreign_key_check failed.")


def _employee_changes(db: sqlite3.Connection) -> list[NameChange]:
    target = {code: (name, synthetic_email(name)) for code, name, *_ in EMPLOYEES}
    rows = db.execute("SELECT id, employee_code, full_name, email FROM employees ORDER BY employee_code").fetchall()
    missing = target.keys() - {code for _, code, _, _ in rows}
    if missing:
        raise ValueError("Missing sample employee codes: " + ", ".join(sorted(missing)))
    email_owners = defaultdict(set)
    for _, code, _, email in rows:
        email_owners[email.casefold()].add(code)
    changes = []
    for row_id, code, name, email in rows:
        if code not in target:
            continue
        new_name, new_email = target[code]
        if email_owners[new_email.casefold()] - {code}:
            raise ValueError(f"The synthetic email for {code} already belongs to another employee.")
        if (name, email) == (new_name, new_email):
            continue
        if email.rpartition("@")[2].casefold() not in {"datastraw.example", "example.com"}:
            raise ValueError(f"{code} has an email outside the recognized synthetic domains.")
        changes.append(NameChange("employees", row_id, code, name, new_name, email, new_email))
    return changes


CATALOG = (
    ("brands", "SELECT id, name FROM brands", BRAND_NAMES),
    ("pods", "SELECT id, name FROM pods", POD_NAMES),
)
RENAME_SQL = {
    "brands": "UPDATE brands SET name = ? WHERE id = ? AND name = ?",
    "pods": "UPDATE pods SET name = ? WHERE id = ? AND name = ?",
}


def _catalog_changes(db: sqlite3.Connection) -> list[NameChange]:
    changes = []
    for table, query, target in CATALOG:
        rows = dict(db.execute(query))
        owners = defaultdict(set)
        for row_id, name in rows.items():
            owners[name.casefold()].add(row_id)
        for row_id, (legacy, current) in target.items():
            if owners[current.casefold()] - {row_id}:
                raise ValueError(f"The destination name {current!r} already belongs to another row in {table}.")
            actual = rows.get(row_id)
            if actual not in (legacy, current):
                raise ValueError(f"Unexpected name for {table} ID {row_id}: {actual!r}. Expected {legacy!r} or {current!r}.")
            if actual != current:
                changes.append(NameChange(table, row_id, str(row_id), actual, current))
    return changes


def _planned_changes(db: sqlite3.Connection, employees_only: bool) -> tuple[NameChange, ...]:
    changes = _employee_changes(db)
    if not employees_only:
        changes.extend(_catalog_changes(db))
    return tuple(changes)


def _backup(path: Path) -> Path:
    backup = path.with_name(f"{path.stem}-before-demo-names-{datetime.now():%Y%m%d-%H%M%S-%f}.db")
    with backup.open("xb"):
        pass
    # A write reservation on the caller's connection keeps this backup current.
    with closing(_connect(path, "ro")) as source, closing(sqlite3.connect(backup)) as copy:
        source.backup(copy)
        _check_integrity(copy)
    return backup


def update_demo_names(
    database: Path, *, apply: bool = False, employees_only: bool = False,
) -> tuple[tuple[NameChange, ...], Path | None]:
    """Return the old/new records and optional backup. The default is read-only."""
    path = database.resolve(strict=True)
    with closing(_connect(path, "rw" if apply else "ro")) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        _check_integrity(db)
        changes = _planned_changes(db, employees_only)
        if not apply or not changes:
            return changes, None

        backup = _backup(path)
        for change in changes:
            if change.table == "employees":
                db.execute(
                    "UPDATE employees SET full_name = ?, email = ? WHERE id = ? AND employee_code = ?",
                    (change.new_name, change.new_email, change.row_id, change.key),
                )
            else:
                db.execute(RENAME_SQL[change.table], (change.new_name, change.row_id, change.old_name))
        if db.total_changes != len(changes) or _planned_changes(db, employees_only):
            raise ValueError("Unexpected record changes. The update was rolled back.")
        _check_integrity(db)
        return changes, backup


def update_employee_names(database: Path, *, apply: bool = False) -> tuple[int, Path | None]:
    """Retain the original employee-only Python API."""
    changes, backup = update_demo_names(database, apply=apply, employees_only=True)
    return len(changes), backup


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Existing SQLite database to inspect.")
    parser.add_argument("--apply", action="store_true", help="Create a backup and write the update.")
    parser.add_argument("--employees-only", action="store_true", help="Skip brand and pod updates.")
    args = parser.parse_args()
    try:
        changes, backup = update_demo_names(args.database, apply=args.apply, employees_only=args.employees_only)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Demo name update stopped: {error}\n")
    for change in changes:
        print(f"{change.table} {change.key}: {change.old_name} -> {change.new_name}")
        if change.old_email is not None:
            print(f"  {change.old_email} -> {change.new_email}")
    if backup:
        print(f"Backup: {backup}")
    if args.apply:
        print(f"Updated {len(changes)} records." if changes else "All requested demo names are already up to date.")
    else:
        print(f"Read-only preview: {len(changes)} records would change.")


if __name__ == "__main__":
    main()
