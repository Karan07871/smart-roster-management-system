"""Database models and session helpers for the Smart Roster Management System.

The tables are normalized: a fact that can repeat is stored in its own row,
and links between tables are foreign keys. Process ids are never packed into
a comma-separated text field.

Pods and employees point at each other (a pod has a lead, and every employee
belongs to a pod). SQLite can create both foreign keys when the tables are
first created. The seed still inserts pods first, employees second, and pod
leads last, because a lead must already exist before the pod can point at them.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    Engine,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)

from config import get_database_url

# Status values stored in the database. The matching CHECK constraints below
# reject anything else, so a typo cannot become a leave or comp-off status.
LEAVE_STATUSES = ("pending", "approved", "rejected")
COMP_OFF_STATUSES = ("pending", "approved", "rejected")
HOLIDAY_POLICIES = ("work", "closed")

# Monday is 0 and Sunday is 6, matching datetime.date.weekday().
MONDAY = 0
SUNDAY = 6


def _allowed_values_sql(column_name: str, allowed: tuple[str, ...]) -> str:
    """Build a CHECK expression such as status IN ('pending', 'approved')."""
    quoted = ", ".join(f"'{value}'" for value in allowed)
    return f"{column_name} IN ({quoted})"


class Base(DeclarativeBase):
    """Shared base class. Every model inherits its metadata from here."""


def validate_working_days(days: object) -> list[int]:
    """Return weekday numbers after checking they are in Monday..Sunday.

    Brand calendars store those numbers as a JSON list. SQLite cannot easily
    check the contents of JSON, so callers and the model listener use this
    function before a row is saved.
    """
    if not isinstance(days, list) or len(days) == 0:
        raise ValueError(
            "working_days must be a non-empty list of weekday integers "
            "(Monday=0 through Sunday=6)."
        )

    normalized: list[int] = []
    for day in days:
        # bool is a subclass of int, so True would otherwise look like weekday 1.
        if isinstance(day, bool) or not isinstance(day, int) or day < MONDAY or day > SUNDAY:
            raise ValueError(
                "working_days must contain weekday integers from 0 (Monday) to 6 (Sunday)."
            )
        if day in normalized:
            raise ValueError("working_days cannot list the same weekday twice.")
        normalized.append(day)
    return normalized


class Pod(Base):
    """An operational team, such as Northstar Care.

    pod_lead_id is nullable on purpose. The seed creates the pod before any
    employee exists, then fills in the lead once employees have primary keys.
    """

    __tablename__ = "pods"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # Unique so one employee cannot be recorded as the lead of two pods.
    # SET NULL keeps the pod if that employee is later removed.
    pod_lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("employees.id", ondelete="SET NULL"),
        unique=True,
        nullable=True,
    )

    # post_update tells SQLAlchemy to write the lead id after the employee row
    # exists, which avoids a circular insert if both objects are saved together.
    pod_lead: Mapped[Employee | None] = relationship(
        back_populates="led_pod",
        foreign_keys="Pod.pod_lead_id",
        post_update=True,
    )
    # passive_deletes leaves the RESTRICT rule to SQLite. The ORM must not
    # blank out employee.pod_id, because that column is required.
    employees: Mapped[list[Employee]] = relationship(
        back_populates="pod",
        foreign_keys="Employee.pod_id",
        passive_deletes=True,
    )
    brands: Mapped[list[Brand]] = relationship(
        back_populates="pod",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"Pod(name={self.name!r})"


class Employee(Base):
    """A person who can be rostered.

    employee_code is the business id (EMP001). The integer primary key is only
    used inside the database so other tables can reference a stable row.
    """

    __tablename__ = "employees"
    __table_args__ = (
        CheckConstraint(
            "max_work_days_per_week BETWEEN 1 AND 7",
            name="max_work_days_range",
        ),
        CheckConstraint(
            "max_consecutive_work_days BETWEEN 1 AND 7",
            name="max_consecutive_days_range",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    # RESTRICT: a pod that still has people cannot be deleted by accident.
    pod_id: Mapped[int] = mapped_column(
        ForeignKey("pods.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    max_work_days_per_week: Mapped[int] = mapped_column(Integer, nullable=False)
    max_consecutive_work_days: Mapped[int] = mapped_column(Integer, nullable=False)

    pod: Mapped[Pod] = relationship(
        back_populates="employees",
        foreign_keys=[pod_id],
    )
    led_pod: Mapped[Pod | None] = relationship(
        back_populates="pod_lead",
        foreign_keys="Pod.pod_lead_id",
        uselist=False,
    )
    assignments: Mapped[list[EmployeeAssignment]] = relationship(
        back_populates="employee",
        cascade="all, delete-orphan",
    )
    weekly_off_preferences: Mapped[list[WeeklyOffPreference]] = relationship(
        back_populates="employee",
        cascade="all, delete-orphan",
    )
    leave_requests: Mapped[list[LeaveRequest]] = relationship(
        back_populates="employee",
        cascade="all, delete-orphan",
    )
    comp_offs: Mapped[list[CompOff]] = relationship(
        back_populates="employee",
        cascade="all, delete-orphan",
    )
    roster_entries: Mapped[list[RosterEntry]] = relationship(
        back_populates="employee",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"Employee(employee_code={self.employee_code!r}, full_name={self.full_name!r})"


class Process(Base):
    """A kind of work, such as Customer Support or Order Processing."""

    __tablename__ = "processes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)

    # Processes are shared reference data. RESTRICT is declared on the child
    # foreign keys, and passive_deletes stops the ORM from deleting those
    # children just because a Process object is deleted in a session.
    rules: Mapped[list[BrandProcessRule]] = relationship(
        back_populates="process",
        passive_deletes=True,
    )
    assignments: Mapped[list[EmployeeAssignment]] = relationship(
        back_populates="process",
        passive_deletes=True,
    )
    roster_links: Mapped[list[RosterEntryProcess]] = relationship(
        back_populates="process",
        passive_deletes=True,
    )

    def __repr__(self) -> str:
        return f"Process(name={self.name!r})"


class Brand(Base):
    """A client brand that belongs to exactly one pod."""

    __tablename__ = "brands"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    pod_id: Mapped[int] = mapped_column(
        ForeignKey("pods.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    pod: Mapped[Pod] = relationship(back_populates="brands")
    rules: Mapped[list[BrandProcessRule]] = relationship(
        back_populates="brand",
        cascade="all, delete-orphan",
    )
    assignments: Mapped[list[EmployeeAssignment]] = relationship(
        back_populates="brand",
        cascade="all, delete-orphan",
    )
    roster_entries: Mapped[list[RosterEntry]] = relationship(
        back_populates="brand",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"Brand(name={self.name!r})"


class BrandProcessRule(Base):
    """How one brand runs one process.

    working_days is a JSON list of weekday integers. SQLite stores JSON as
    text, and SQLAlchemy turns it back into a Python list when the row is read.
    A brand can have different rules for different processes: for example
    phone support all week, and email support only on weekdays.
    """

    __tablename__ = "brand_process_rules"
    __table_args__ = (
        UniqueConstraint(
            "brand_id",
            "process_id",
            name="uq_brand_process_rules_brand_process",
        ),
        CheckConstraint("minimum_staff >= 1", name="minimum_staff_positive"),
        CheckConstraint(
            _allowed_values_sql("public_holiday_policy", HOLIDAY_POLICIES),
            name="holiday_policy_known",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    brand_id: Mapped[int] = mapped_column(
        ForeignKey("brands.id", ondelete="CASCADE"),
        nullable=False,
    )
    process_id: Mapped[int] = mapped_column(
        ForeignKey("processes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    working_days: Mapped[list[int]] = mapped_column(JSON, nullable=False)
    public_holiday_policy: Mapped[str] = mapped_column(String(10), nullable=False)
    minimum_staff: Mapped[int] = mapped_column(Integer, nullable=False)
    shift_name: Mapped[str] = mapped_column(String(50), nullable=False)

    brand: Mapped[Brand] = relationship(back_populates="rules")
    process: Mapped[Process] = relationship(back_populates="rules")

    def __repr__(self) -> str:
        return (
            f"BrandProcessRule(brand_id={self.brand_id}, process_id={self.process_id}, "
            f"shift_name={self.shift_name!r})"
        )


class StaffingOverride(Base):
    """A positive minimum for one weekday or date of an existing working rule."""

    __tablename__ = "staffing_overrides"
    __table_args__ = (
        CheckConstraint("minimum_staff >= 1", name="override_minimum_positive"),
        CheckConstraint(
            "(weekday IS NOT NULL AND weekday BETWEEN 0 AND 6 AND specific_date IS NULL)"
            " OR (weekday IS NULL AND specific_date IS NOT NULL)",
            name="override_one_valid_day",
        ),
        UniqueConstraint("rule_id", "weekday", name="uq_staffing_override_weekday"),
        UniqueConstraint("rule_id", "specific_date", name="uq_staffing_override_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rule_id: Mapped[int] = mapped_column(ForeignKey("brand_process_rules.id", ondelete="CASCADE"))
    weekday: Mapped[int | None] = mapped_column(Integer)
    specific_date: Mapped[date | None] = mapped_column(Date)
    minimum_staff: Mapped[int] = mapped_column(Integer)


class EmployeeAssignment(Base):
    """One employee qualified for one process on one brand.

    The same person can have several rows (several processes, or several
    brands). Two people on the same brand and process also get two rows.
    That is the single-resource versus multi-resource distinction: count
    distinct employees per brand, not the number of rows.
    """

    __tablename__ = "employee_assignments"
    __table_args__ = (
        UniqueConstraint(
            "employee_id",
            "brand_id",
            "process_id",
            name="uq_employee_assignments_employee_brand_process",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="effective_range_ordered",
        ),
        # The unique index starts with employee_id. Brand lookups need their own.
        Index("ix_employee_assignments_brand_id", "brand_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
    )
    brand_id: Mapped[int] = mapped_column(
        ForeignKey("brands.id", ondelete="CASCADE"),
        nullable=False,
    )
    process_id: Mapped[int] = mapped_column(
        ForeignKey("processes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)

    employee: Mapped[Employee] = relationship(back_populates="assignments")
    brand: Mapped[Brand] = relationship(back_populates="assignments")
    process: Mapped[Process] = relationship(back_populates="assignments")

    def __repr__(self) -> str:
        return (
            f"EmployeeAssignment(employee_id={self.employee_id}, "
            f"brand_id={self.brand_id}, process_id={self.process_id})"
        )


class WeeklyOffPreference(Base):
    """A weekday an employee would prefer to have off.

    priority 1 is the strongest preference. A second row for the same person
    uses a larger number, for example Saturday=1 and Sunday=2.
    """

    __tablename__ = "weekly_off_preferences"
    __table_args__ = (
        UniqueConstraint(
            "employee_id",
            "weekday",
            name="uq_weekly_off_preferences_employee_weekday",
        ),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="weekday_range"),
        CheckConstraint("priority >= 1", name="priority_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
    )
    weekday: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="weekly_off_preferences")


class Holiday(Base):
    """A public holiday for a region. Sample data uses region 'IN'."""

    __tablename__ = "holidays"
    __table_args__ = (
        UniqueConstraint(
            "holiday_date",
            "region",
            "name",
            name="uq_holidays_date_region_name",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Named holiday_date so it is not confused with the Python date type.
    holiday_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    region: Mapped[str] = mapped_column(String(20), nullable=False)


class LeaveRequest(Base):
    """A request for leave across a start date and an end date, inclusive."""

    __tablename__ = "leave_requests"
    __table_args__ = (
        # Identifies one sample request so the seed can be run twice safely.
        UniqueConstraint(
            "employee_id",
            "start_date",
            "end_date",
            "leave_type",
            name="uq_leave_requests_employee_range_type",
        ),
        CheckConstraint("end_date >= start_date", name="leave_range_ordered"),
        CheckConstraint(
            _allowed_values_sql("status", LEAVE_STATUSES),
            name="leave_status_known",
        ),
        Index("ix_leave_requests_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    # leave_type stays free text ("annual", "sick", ...). status is constrained
    # because workflow code has to trust those three values.
    leave_type: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="leave_requests")


class CompOff(Base):
    """A compensatory off earned by an employee for a specific date of work."""

    __tablename__ = "comp_offs"
    __table_args__ = (
        UniqueConstraint(
            "employee_id",
            "comp_off_date",
            name="uq_comp_offs_employee_date",
        ),
        CheckConstraint(
            _allowed_values_sql("status", COMP_OFF_STATUSES),
            name="comp_off_status_known",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
    )
    comp_off_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="comp_offs")


class CompOffUse(Base):
    """One approved day taken against an earned CompOff record."""

    __tablename__ = "comp_off_uses"

    comp_off_id: Mapped[int] = mapped_column(
        ForeignKey("comp_offs.id", ondelete="CASCADE"), primary_key=True,
    )
    taken_on: Mapped[date] = mapped_column(Date, nullable=False, index=True)


class RosterEntry(Base):
    """One employee's allocation on one date and shift.

    For this MVP an employee can appear only once on a given date, even on a
    different shift or brand. Which processes that allocation covers is stored
    in roster_entry_processes, one row per process.

    Rows are not seeded in this phase. The scheduler will fill this table later.
    It should only roster an employee for a brand and process they are assigned
    to; that qualification rule lives in the future scheduling code.
    """

    __tablename__ = "roster_entries"
    __table_args__ = (
        UniqueConstraint(
            "employee_id",
            "roster_date",
            name="uq_roster_entries_employee_date",
        ),
        Index("ix_roster_entries_brand_date", "brand_id", "roster_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(
        ForeignKey("employees.id", ondelete="CASCADE"),
        nullable=False,
    )
    brand_id: Mapped[int] = mapped_column(
        ForeignKey("brands.id", ondelete="CASCADE"),
        nullable=False,
    )
    roster_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    shift_name: Mapped[str] = mapped_column(String(50), nullable=False)

    employee: Mapped[Employee] = relationship(back_populates="roster_entries")
    brand: Mapped[Brand] = relationship(back_populates="roster_entries")
    processes: Mapped[list[RosterEntryProcess]] = relationship(
        back_populates="roster_entry",
        cascade="all, delete-orphan",
    )


class RosterEntryProcess(Base):
    """Links one roster entry to one process it covers.

    This association table replaces a comma-separated list of process ids.
    The unique constraint stops the same process being attached twice.
    """

    __tablename__ = "roster_entry_processes"
    __table_args__ = (
        UniqueConstraint(
            "roster_entry_id",
            "process_id",
            name="uq_roster_entry_processes_entry_process",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    roster_entry_id: Mapped[int] = mapped_column(
        ForeignKey("roster_entries.id", ondelete="CASCADE"),
        nullable=False,
    )
    process_id: Mapped[int] = mapped_column(
        ForeignKey("processes.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    roster_entry: Mapped[RosterEntry] = relationship(back_populates="processes")
    process: Mapped[Process] = relationship(back_populates="roster_links")


@event.listens_for(BrandProcessRule, "before_insert")
@event.listens_for(BrandProcessRule, "before_update")
def _normalize_working_days(
    _mapper: object,
    _connection: object,
    target: BrandProcessRule,
) -> None:
    """Sort and check working_days before SQLite stores the JSON text."""
    target.working_days = sorted(validate_working_days(target.working_days))


_engines: dict[str, Engine] = {}


def _enable_sqlite_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
    """Turn on foreign key checks for this SQLite connection.

    SQLite leaves foreign keys off unless every connection asks for them.
    Without this, a bad pod_id or employee_id would be saved silently.
    """
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def _build_engine(database_url: str) -> Engine:
    """Create an engine and, for SQLite, enforce foreign keys on connect."""
    # Streamlit can touch a connection from more than one thread during a rerun.
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},
    )
    if database_url.startswith("sqlite"):
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def get_engine(database_url: str | None = None) -> Engine:
    """Return an engine for the given URL, or for the configured default.

    A custom URL gets its own engine. Tests pass a temporary file here so the
    project roster.db is never opened.
    """
    url = database_url if database_url is not None else get_database_url()
    engine = _engines.get(url)
    if engine is None:
        engine = _build_engine(url)
        _engines[url] = engine
    return engine


def dispose_engine(engine: Engine) -> None:
    """Close an engine and drop it from the cache.

    Tests call this so Windows can delete the temporary database file.
    """
    engine.dispose()
    for url, cached in list(_engines.items()):
        if cached is engine:
            del _engines[url]


# Factory for the normal project database. Calling SessionLocal() opens a session.
# expire_on_commit=False keeps loaded attributes readable after commit.
SessionLocal = sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """Return a session factory. Tests pass the temporary engine."""
    if engine is None:
        return SessionLocal
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def get_db_session(engine: Engine | None = None) -> Iterator[Session]:
    """Open a session, commit if the block succeeds, and roll back on errors.

    seed_database() does not commit by itself. This helper is the usual place
    that commit happens for command-line seeding.
    """
    session = get_session_factory(engine)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db(engine: Engine | None = None) -> None:
    """Create any missing tables. Safe to call more than once."""
    # Existing databases acquire the optional tables only through explicit migrations.
    optional = {CompOffUse.__table__, StaffingOverride.__table__}
    tables = [table for table in Base.metadata.tables.values() if table not in optional]
    Base.metadata.create_all(engine or get_engine(), tables=tables)


def install_comp_off_schema(engine: Engine) -> None:
    """Install the additive comp-off usage table on an explicitly selected database."""
    CompOffUse.__table__.create(engine, checkfirst=True)


def install_staffing_override_schema(engine: Engine) -> None:
    """Install staffing override storage on an explicitly selected database."""
    StaffingOverride.__table__.create(engine, checkfirst=True)
