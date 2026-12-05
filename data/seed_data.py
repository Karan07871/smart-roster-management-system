"""Deterministic sample data for the RosterIQ.

The dataset is fixed: 5 pods, 30 employees, 5 processes, and 25 brands.
Twenty brands have one distinct employee (single-resource). Five brands have
three distinct employees (multi-resource). Running this module again updates
the same rows instead of inserting duplicates.

Assumptions used while building the sample:
- The planning year is 2026, so dates, leave, and holidays use that year.
- A brand is single-resource when exactly one distinct employee has any
  assignment on it, even if that person covers more than one process.
- Extra assignments that put one person on a second brand are attached only
  to brands that are already multi-resource. That keeps the 20 / 5 split.
- Sample employees only work brands inside their own pod. The database does
  not forbid cross-pod work; the seed checks the sample stays inside the pod.
- Roster tables are created by init_db(), but no roster rows are inserted.
  Building the schedule belongs to a later phase.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import TypeVar

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from data.catalog_names import BRAND_NAMES, POD_NAMES

from database import (
    MONDAY,
    SUNDAY,
    Brand,
    BrandProcessRule,
    CompOff,
    Employee,
    EmployeeAssignment,
    Holiday,
    LeaveRequest,
    Pod,
    Process,
    WeeklyOffPreference,
    get_db_session,
    init_db,
)

# Monday=0 ... Sunday=6. Same numbering as datetime.date.weekday().
ALL_WEEK = [0, 1, 2, 3, 4, 5, 6]
MON_SAT = [0, 1, 2, 3, 4, 5]
MON_FRI = [0, 1, 2, 3, 4]

# Open-ended sample assignments start on the first day of the planning year.
ASSIGNMENT_START = date(2026, 1, 1)

PODS: list[dict[str, str]] = [
    {"name": "Alpha Operations", "lead_code": "EMP001"},
    {"name": "Horizon CX", "lead_code": "EMP007"},
    {"name": "Apex Operations", "lead_code": "EMP013"},
    {"name": "Elevate Solutions", "lead_code": "EMP019"},
    {"name": "Pulse Engagement", "lead_code": "EMP025"},
]

# code, full name, pod, max days per week, max consecutive days.
# Limits of 6 are for people who cover a 7-day process. Everyone else is 5.
EMPLOYEES: list[tuple[str, str, str, int, int]] = [
    ("EMP001", "Aarav Sharma", "Alpha Operations", 6, 6),
    ("EMP002", "Priya Patel", "Alpha Operations", 5, 5),
    ("EMP003", "Rahul Verma", "Alpha Operations", 6, 6),
    ("EMP004", "Sneha Kulkarni", "Alpha Operations", 5, 5),
    ("EMP005", "Arjun Mehta", "Alpha Operations", 6, 6),
    ("EMP006", "Ananya Desai", "Alpha Operations", 6, 6),
    ("EMP007", "Rohan Gupta", "Horizon CX", 6, 6),
    ("EMP008", "Neha Joshi", "Horizon CX", 5, 5),
    ("EMP009", "Aditya Singh", "Horizon CX", 5, 5),
    ("EMP010", "Kavya Nair", "Horizon CX", 5, 5),
    ("EMP011", "Siddharth Rao", "Horizon CX", 5, 5),
    ("EMP012", "Pooja Shah", "Horizon CX", 5, 5),
    ("EMP013", "Meera Iyer", "Apex Operations", 5, 5),
    ("EMP014", "Vikram Malhotra", "Apex Operations", 6, 6),
    ("EMP015", "Riya Fernandes", "Apex Operations", 5, 5),
    ("EMP016", "Kunal Jadhav", "Apex Operations", 5, 5),
    ("EMP017", "Ishita Banerjee", "Apex Operations", 5, 5),
    ("EMP018", "Akash Yadav", "Apex Operations", 5, 5),
    ("EMP019", "Nikhil Reddy", "Elevate Solutions", 5, 5),
    ("EMP020", "Aditi Mishra", "Elevate Solutions", 6, 6),
    ("EMP021", "Varun Kapoor", "Elevate Solutions", 5, 5),
    ("EMP022", "Simran Kaur", "Elevate Solutions", 6, 6),
    ("EMP023", "Harsh Jain", "Elevate Solutions", 5, 5),
    ("EMP024", "Shreya Chatterjee", "Elevate Solutions", 5, 5),
    ("EMP025", "Vivek Menon", "Pulse Engagement", 6, 6),
    ("EMP026", "Diya Thakur", "Pulse Engagement", 5, 5),
    ("EMP027", "Saurabh Patil", "Pulse Engagement", 6, 6),
    ("EMP028", "Tanvi Bhat", "Pulse Engagement", 5, 5),
    ("EMP029", "Abhishek Sinha", "Pulse Engagement", 6, 6),
    ("EMP030", "Ayesha Khan", "Pulse Engagement", 6, 6),
]

PROCESSES = [
    "Customer Support",
    "Email Support",
    "Order Processing",
    "Quality Assurance",
    "Social Media",
]

# Each pod owns five brands. The last brand in each pod is multi-resource.
BRANDS: list[tuple[str, str]] = [
    ("UrbanVastra", "Alpha Operations"),
    ("NaturGlow", "Alpha Operations"),
    ("Aaranya Naturals", "Alpha Operations"),
    ("FitSutra", "Alpha Operations"),
    ("VedaBloom", "Alpha Operations"),
    ("DesiThreads", "Horizon CX"),
    ("ChaiRoots", "Horizon CX"),
    ("TerraCraft India", "Horizon CX"),
    ("ZestBite", "Horizon CX"),
    ("AuraLeaf", "Horizon CX"),
    ("RasoiCraft", "Apex Operations"),
    ("Nivara Living", "Apex Operations"),
    ("PawMitra", "Apex Operations"),
    ("NutriRoots", "Apex Operations"),
    ("RoamKart", "Apex Operations"),
    ("Saanvi Jewels", "Elevate Solutions"),
    ("LoomStory", "Elevate Solutions"),
    ("GadgetMitra", "Elevate Solutions"),
    ("KitaabCo", "Elevate Solutions"),
    ("SportSutra", "Elevate Solutions"),
    ("GharNest", "Pulse Engagement"),
    ("GlowVeda", "Pulse Engagement"),
    ("LittleAnkur", "Pulse Engagement"),
    ("EcoVastra", "Pulse Engagement"),
    ("InkKatha", "Pulse Engagement"),
]

# brand, process, working days, holiday policy, minimum staff, shift.
# Several brands repeat with a different process and a different calendar.
RULES: list[tuple[str, str, list[int], str, int, str]] = [
    ("UrbanVastra", "Customer Support", ALL_WEEK, "work", 1, "Day"),
    ("UrbanVastra", "Email Support", MON_FRI, "closed", 1, "Morning"),
    ("NaturGlow", "Order Processing", MON_FRI, "closed", 1, "Day"),
    ("Aaranya Naturals", "Customer Support", ALL_WEEK, "work", 1, "Day"),
    ("FitSutra", "Quality Assurance", MON_FRI, "closed", 1, "Day"),
    ("VedaBloom", "Customer Support", ALL_WEEK, "work", 2, "Day"),
    ("VedaBloom", "Email Support", MON_SAT, "closed", 1, "Evening"),
    ("DesiThreads", "Customer Support", MON_SAT, "work", 1, "Day"),
    ("DesiThreads", "Social Media", ALL_WEEK, "work", 1, "Evening"),
    ("ChaiRoots", "Email Support", MON_SAT, "closed", 1, "Morning"),
    ("TerraCraft India", "Order Processing", MON_FRI, "closed", 1, "Day"),
    ("ZestBite", "Quality Assurance", MON_SAT, "work", 1, "Day"),
    ("AuraLeaf", "Customer Support", MON_SAT, "closed", 1, "Morning"),
    ("AuraLeaf", "Email Support", MON_FRI, "closed", 1, "Morning"),
    ("AuraLeaf", "Social Media", ALL_WEEK, "work", 1, "Evening"),
    ("RasoiCraft", "Order Processing", MON_SAT, "work", 1, "Day"),
    ("RasoiCraft", "Quality Assurance", MON_FRI, "closed", 1, "Day"),
    ("Nivara Living", "Customer Support", ALL_WEEK, "work", 1, "Evening"),
    ("PawMitra", "Email Support", MON_FRI, "closed", 1, "Morning"),
    ("NutriRoots", "Order Processing", MON_SAT, "closed", 1, "Day"),
    ("RoamKart", "Order Processing", MON_SAT, "work", 2, "Morning"),
    ("RoamKart", "Quality Assurance", MON_FRI, "closed", 1, "Day"),
    ("Saanvi Jewels", "Quality Assurance", MON_FRI, "closed", 1, "Day"),
    ("LoomStory", "Customer Support", ALL_WEEK, "work", 1, "Day"),
    ("LoomStory", "Email Support", MON_FRI, "closed", 1, "Evening"),
    ("GadgetMitra", "Order Processing", MON_SAT, "work", 1, "Morning"),
    ("KitaabCo", "Social Media", ALL_WEEK, "work", 1, "Evening"),
    ("SportSutra", "Quality Assurance", MON_FRI, "closed", 2, "Day"),
    ("SportSutra", "Customer Support", MON_SAT, "work", 1, "Morning"),
    ("GharNest", "Social Media", ALL_WEEK, "work", 1, "Evening"),
    ("GharNest", "Customer Support", MON_FRI, "closed", 1, "Morning"),
    ("GlowVeda", "Email Support", MON_FRI, "closed", 1, "Morning"),
    # Seven-day brand that still closes on public holidays.
    ("LittleAnkur", "Social Media", ALL_WEEK, "closed", 1, "Evening"),
    ("EcoVastra", "Order Processing", MON_FRI, "closed", 1, "Day"),
    ("InkKatha", "Social Media", ALL_WEEK, "work", 2, "Evening"),
    ("InkKatha", "Customer Support", MON_SAT, "closed", 1, "Day"),
]

# employee code, brand, process. One row per qualification.
# VedaBloom Customer Support is the shared-process example: EMP005 and EMP006.
ASSIGNMENTS: list[tuple[str, str, str]] = [
    ("EMP001", "UrbanVastra", "Customer Support"),
    ("EMP001", "UrbanVastra", "Email Support"),
    ("EMP001", "VedaBloom", "Email Support"),
    ("EMP002", "NaturGlow", "Order Processing"),
    ("EMP003", "Aaranya Naturals", "Customer Support"),
    ("EMP004", "FitSutra", "Quality Assurance"),
    ("EMP005", "VedaBloom", "Customer Support"),
    ("EMP006", "VedaBloom", "Customer Support"),
    ("EMP007", "DesiThreads", "Customer Support"),
    ("EMP007", "DesiThreads", "Social Media"),
    ("EMP007", "AuraLeaf", "Social Media"),
    ("EMP008", "ChaiRoots", "Email Support"),
    ("EMP009", "TerraCraft India", "Order Processing"),
    ("EMP010", "ZestBite", "Quality Assurance"),
    ("EMP011", "AuraLeaf", "Customer Support"),
    ("EMP012", "AuraLeaf", "Email Support"),
    ("EMP013", "RasoiCraft", "Order Processing"),
    ("EMP013", "RasoiCraft", "Quality Assurance"),
    ("EMP014", "Nivara Living", "Customer Support"),
    ("EMP015", "PawMitra", "Email Support"),
    ("EMP016", "NutriRoots", "Order Processing"),
    ("EMP016", "RoamKart", "Quality Assurance"),
    ("EMP017", "RoamKart", "Order Processing"),
    ("EMP018", "RoamKart", "Order Processing"),
    ("EMP019", "Saanvi Jewels", "Quality Assurance"),
    ("EMP019", "SportSutra", "Quality Assurance"),
    ("EMP020", "LoomStory", "Customer Support"),
    ("EMP020", "LoomStory", "Email Support"),
    ("EMP021", "GadgetMitra", "Order Processing"),
    ("EMP022", "KitaabCo", "Social Media"),
    ("EMP023", "SportSutra", "Quality Assurance"),
    ("EMP024", "SportSutra", "Customer Support"),
    ("EMP025", "GharNest", "Social Media"),
    ("EMP025", "GharNest", "Customer Support"),
    ("EMP025", "InkKatha", "Customer Support"),
    ("EMP026", "GlowVeda", "Email Support"),
    ("EMP027", "LittleAnkur", "Social Media"),
    ("EMP028", "EcoVastra", "Order Processing"),
    ("EMP029", "InkKatha", "Social Media"),
    ("EMP030", "InkKatha", "Social Media"),
]

# employee code, weekday, priority. Priority 1 is the day they most want off.
WEEKLY_OFFS: list[tuple[str, int, int]] = [
    ("EMP002", SUNDAY, 1),
    ("EMP003", 5, 1),
    ("EMP003", SUNDAY, 2),
    ("EMP004", 4, 1),
    ("EMP008", SUNDAY, 1),
    ("EMP014", 5, 1),
    ("EMP021", SUNDAY, 1),
    ("EMP026", SUNDAY, 1),
]

HOLIDAYS: list[tuple[date, str, str]] = [
    (date(2026, 1, 1), "New Year's Day", "IN"),
    (date(2026, 1, 26), "Republic Day", "IN"),
    (date(2026, 5, 1), "Labour Day", "IN"),
    (date(2026, 8, 15), "Independence Day", "IN"),
    (date(2026, 10, 2), "Gandhi Jayanti", "IN"),
    (date(2026, 12, 25), "Christmas Day", "IN"),
    (date(2026, 12, 31), "Year-End Public Holiday", "IN"),
]

# code, start, end, leave type, status, reason.
LEAVES: list[tuple[str, date, date, str, str, str]] = [
    ("EMP003", date(2026, 12, 10), date(2026, 12, 12), "annual", "approved", "Family travel"),
    ("EMP008", date(2026, 12, 15), date(2026, 12, 16), "sick", "pending", "Fever and rest"),
    ("EMP012", date(2026, 12, 18), date(2026, 12, 19), "annual", "approved", "Attending a wedding"),
    ("EMP014", date(2026, 11, 20), date(2026, 11, 21), "personal", "approved", "Personal errand"),
    ("EMP021", date(2026, 12, 22), date(2026, 12, 24), "annual", "pending", "Year-end break"),
    ("EMP027", date(2026, 12, 8), date(2026, 12, 8), "unpaid", "rejected", "Short notice request"),
]

# code, date worked, status. These are sample comp-off records, not a full balance.
COMP_OFFS: list[tuple[str, date, str]] = [
    ("EMP005", date(2026, 11, 29), "approved"),
    ("EMP006", date(2026, 8, 15), "rejected"),
    ("EMP017", date(2026, 12, 6), "pending"),
    ("EMP029", date(2026, 10, 2), "approved"),
]


def _check_seed_constants() -> None:
    """Fail before touching the database if the sample tables contradict each other."""
    if len(PODS) != 5:
        raise RuntimeError(f"Expected 5 pods, found {len(PODS)}.")
    if len(EMPLOYEES) != 30:
        raise RuntimeError(f"Expected 30 employees, found {len(EMPLOYEES)}.")
    if len(PROCESSES) != 5:
        raise RuntimeError(f"Expected 5 processes, found {len(PROCESSES)}.")
    if len(BRANDS) != 25:
        raise RuntimeError(f"Expected 25 brands, found {len(BRANDS)}.")
    if [name for name, _ in BRANDS] != [current for _, current in BRAND_NAMES.values()]:
        raise RuntimeError("The brand seed order must match the verified catalog IDs.")
    if [row["name"] for row in PODS] != [current for _, current in POD_NAMES.values()]:
        raise RuntimeError("The pod seed order must match the verified catalog IDs.")
    if not 5 <= len(HOLIDAYS) <= 8:
        raise RuntimeError(f"Expected 5 to 8 holidays, found {len(HOLIDAYS)}.")

    employee_codes = [row[0] for row in EMPLOYEES]
    if len(set(employee_codes)) != len(employee_codes):
        raise RuntimeError("Employee codes must be unique.")
    if len({row[1] for row in EMPLOYEES}) != len(EMPLOYEES):
        raise RuntimeError("Employee names must be unique so generated emails do not clash.")

    known_pods = {row["name"] for row in PODS}
    if {pod_name for _brand, pod_name in BRANDS} != known_pods:
        raise RuntimeError("Every brand must belong to a known pod, and every pod needs brands.")
    if {row[2] for row in EMPLOYEES} != known_pods:
        raise RuntimeError("Every employee must belong to a known pod.")

    rule_keys = {(brand, process) for brand, process, *_rest in RULES}
    assignment_keys = {(brand, process) for _code, brand, process in ASSIGNMENTS}
    if rule_keys != assignment_keys:
        missing = assignment_keys - rule_keys
        extra = rule_keys - assignment_keys
        raise RuntimeError(f"Rules and assignments do not match. Missing rules: {missing}. Extra rules: {extra}.")
    if len(ASSIGNMENTS) != len(set(ASSIGNMENTS)):
        raise RuntimeError("An employee/brand/process assignment is listed twice.")

    people_by_brand: dict[str, set[str]] = defaultdict(set)
    people_by_pair: dict[tuple[str, str], set[str]] = defaultdict(set)
    for code, brand, process in ASSIGNMENTS:
        people_by_brand[brand].add(code)
        people_by_pair[(brand, process)].add(code)

    assigned_codes = {code for code, _brand, _process in ASSIGNMENTS}
    if assigned_codes != set(employee_codes):
        missing_people = set(employee_codes) - assigned_codes
        raise RuntimeError(f"Every employee needs an assignment. Missing: {sorted(missing_people)}.")

    single = [brand for brand, people in people_by_brand.items() if len(people) == 1]
    multi = [brand for brand, people in people_by_brand.items() if len(people) >= 2]
    if len(single) != 20 or len(multi) != 5 or len(people_by_brand) != 25:
        raise RuntimeError(
            "Brand staffing must be 20 single-resource brands and 5 multi-resource brands. "
            f"Found {len(single)} single and {len(multi)} multi."
        )
    if len(people_by_pair[("VedaBloom", "Customer Support")]) < 2:
        raise RuntimeError("VedaBloom Customer Support must be staffed by two employees.")
    if ("VedaBloom", "Customer Support") not in {(brand, "Customer Support") for brand in multi}:
        raise RuntimeError("The shared-process example must sit on a multi-resource brand.")


ModelT = TypeVar("ModelT")


def _upsert(
    session: Session,
    model: type[ModelT],
    keys: dict[str, object],
    values: dict[str, object],
) -> ModelT:
    """Insert a row or update it when the natural key is already present.

    Matching on a natural key (name, employee code, or a unique pair) is what
    makes a second seed run safe. A new primary key is not created for a row
    we already have.
    """
    existing = session.scalars(select(model).filter_by(**keys)).one_or_none()
    if existing is None:
        existing = model(**keys, **values)
        session.add(existing)
        return existing
    for field, value in values.items():
        setattr(existing, field, value)
    return existing


def synthetic_email(full_name: str) -> str:
    """Build a stable fake address. Names in the sample are unique."""
    return full_name.lower().replace(" ", ".") + "@example.com"


def _seed_pods(session: Session) -> dict[str, Pod]:
    """Create pods without leads. Employees do not exist yet."""
    pods: dict[str, Pod] = {}
    for row in PODS:
        pods[row["name"]] = _upsert(session, Pod, {"name": row["name"]}, {})
    session.flush()
    return pods


def _seed_employees(session: Session, pods: dict[str, Pod]) -> dict[str, Employee]:
    """Create employees and attach each one to a pod that already has an id."""
    employees: dict[str, Employee] = {}
    for code, full_name, pod_name, max_week, max_consecutive in EMPLOYEES:
        employees[code] = _upsert(
            session,
            Employee,
            {"employee_code": code},
            {
                "full_name": full_name,
                "email": synthetic_email(full_name),
                "pod_id": pods[pod_name].id,
                "is_active": True,
                "max_work_days_per_week": max_week,
                "max_consecutive_work_days": max_consecutive,
            },
        )
    session.flush()
    return employees


def _assign_pod_leads(
    session: Session,
    pods: dict[str, Pod],
    employees: dict[str, Employee],
) -> None:
    """Point each pod at its lead now that both rows exist."""
    for row in PODS:
        lead = employees[row["lead_code"]]
        pod = pods[row["name"]]
        # The lead is a member of this pod. Checked again after flush.
        if lead.pod_id != pod.id:
            raise RuntimeError(f"{lead.employee_code} cannot lead {pod.name} without belonging to it.")
        pod.pod_lead_id = lead.id
    session.flush()


def _seed_processes(session: Session) -> dict[str, Process]:
    processes: dict[str, Process] = {}
    for name in PROCESSES:
        processes[name] = _upsert(session, Process, {"name": name}, {})
    session.flush()
    return processes


def _seed_brands(session: Session, pods: dict[str, Pod]) -> dict[str, Brand]:
    brands: dict[str, Brand] = {}
    for name, pod_name in BRANDS:
        brands[name] = _upsert(
            session,
            Brand,
            {"name": name},
            {"pod_id": pods[pod_name].id},
        )
    session.flush()
    return brands


def _seed_rules(
    session: Session,
    brands: dict[str, Brand],
    processes: dict[str, Process],
) -> None:
    for brand_name, process_name, working_days, policy, minimum_staff, shift_name in RULES:
        _upsert(
            session,
            BrandProcessRule,
            {
                "brand_id": brands[brand_name].id,
                "process_id": processes[process_name].id,
            },
            {
                "working_days": list(working_days),
                "public_holiday_policy": policy,
                "minimum_staff": minimum_staff,
                "shift_name": shift_name,
            },
        )
    session.flush()


def _seed_assignments(
    session: Session,
    employees: dict[str, Employee],
    brands: dict[str, Brand],
    processes: dict[str, Process],
) -> None:
    for code, brand_name, process_name in ASSIGNMENTS:
        _upsert(
            session,
            EmployeeAssignment,
            {
                "employee_id": employees[code].id,
                "brand_id": brands[brand_name].id,
                "process_id": processes[process_name].id,
            },
            {
                "active": True,
                "effective_from": ASSIGNMENT_START,
                "effective_to": None,
            },
        )
    session.flush()


def _seed_weekly_off_preferences(session: Session, employees: dict[str, Employee]) -> None:
    for code, weekday, priority in WEEKLY_OFFS:
        _upsert(
            session,
            WeeklyOffPreference,
            {"employee_id": employees[code].id, "weekday": weekday},
            {"priority": priority},
        )
    session.flush()


def _seed_holidays(session: Session) -> None:
    for holiday_date, name, region in HOLIDAYS:
        _upsert(
            session,
            Holiday,
            {"holiday_date": holiday_date, "name": name, "region": region},
            {},
        )
    session.flush()


def _seed_leave_requests(session: Session, employees: dict[str, Employee]) -> None:
    for code, start_date, end_date, leave_type, status, reason in LEAVES:
        _upsert(
            session,
            LeaveRequest,
            {
                "employee_id": employees[code].id,
                "start_date": start_date,
                "end_date": end_date,
                "leave_type": leave_type,
            },
            {"status": status, "reason": reason},
        )
    session.flush()


def _seed_comp_offs(session: Session, employees: dict[str, Employee]) -> None:
    for code, comp_off_date, status in COMP_OFFS:
        _upsert(
            session,
            CompOff,
            {"employee_id": employees[code].id, "comp_off_date": comp_off_date},
            {"status": status},
        )
    session.flush()


def _brand_employee_counts(session: Session) -> dict[str, int]:
    """Distinct employees assigned to each brand. This is the resource split."""
    stmt = (
        select(Brand.name, func.count(func.distinct(EmployeeAssignment.employee_id)))
        .join(EmployeeAssignment, EmployeeAssignment.brand_id == Brand.id)
        .group_by(Brand.name)
    )
    return {name: count for name, count in session.execute(stmt)}


def _assert_seed_invariants(session: Session) -> None:
    """Check the saved rows, not just the Python lists, before the caller commits."""
    counts = {
        "pods": session.scalar(select(func.count()).select_from(Pod)),
        "employees": session.scalar(select(func.count()).select_from(Employee)),
        "brands": session.scalar(select(func.count()).select_from(Brand)),
        "processes": session.scalar(select(func.count()).select_from(Process)),
        "assignments": session.scalar(select(func.count()).select_from(EmployeeAssignment)),
    }
    expected = {
        "pods": 5,
        "employees": 30,
        "brands": 25,
        "processes": 5,
        "assignments": len(ASSIGNMENTS),
    }
    if counts != expected:
        raise RuntimeError(f"Seed counts were {counts}, expected {expected}.")

    resource_counts = _brand_employee_counts(session)
    single = sum(1 for count in resource_counts.values() if count == 1)
    multi = sum(1 for count in resource_counts.values() if count >= 2)
    if len(resource_counts) != 25 or single != 20 or multi != 5:
        raise RuntimeError(f"Resource split was {single} single and {multi} multi.")

    unassigned = session.scalars(
        select(Employee.employee_code)
        .outerjoin(EmployeeAssignment, EmployeeAssignment.employee_id == Employee.id)
        .where(EmployeeAssignment.id.is_(None))
    ).all()
    if unassigned:
        raise RuntimeError(f"Employees with no assignment: {list(unassigned)}.")

    shared = session.execute(
        select(Brand.name, Process.name, func.count(func.distinct(EmployeeAssignment.employee_id)))
        .join(EmployeeAssignment, EmployeeAssignment.brand_id == Brand.id)
        .join(Process, Process.id == EmployeeAssignment.process_id)
        .where(Brand.name == "VedaBloom", Process.name == "Customer Support")
        .group_by(Brand.name, Process.name)
    ).one()
    if shared[2] < 2 or resource_counts["VedaBloom"] < 2:
        raise RuntimeError("VedaBloom Customer Support is not a shared multi-resource process.")

    mismatched_pod = session.execute(
        select(Employee.employee_code, Brand.name)
        .join(EmployeeAssignment, EmployeeAssignment.employee_id == Employee.id)
        .join(Brand, Brand.id == EmployeeAssignment.brand_id)
        .where(Employee.pod_id != Brand.pod_id)
    ).all()
    if mismatched_pod:
        raise RuntimeError(f"Assignments cross pods: {mismatched_pod}.")

    leads = session.execute(
        select(Pod.name, Employee.employee_code).join(Employee, Pod.pod_lead_id == Employee.id)
    ).all()
    if len(leads) != 5:
        raise RuntimeError(f"Expected 5 pod leads, found {len(leads)}.")
    lead_outside_pod = session.execute(
        select(Pod.name)
        .join(Employee, Pod.pod_lead_id == Employee.id)
        .where(Employee.pod_id != Pod.id)
    ).all()
    if lead_outside_pod:
        raise RuntimeError(f"Pod leads must belong to their pod: {lead_outside_pod}.")

    rules = session.scalars(select(BrandProcessRule)).all()
    if len(rules) != len(RULES):
        raise RuntimeError(f"Expected {len(RULES)} brand-process rules, found {len(rules)}.")
    by_brand: dict[int, list[tuple[tuple[int, ...], str]]] = defaultdict(list)
    staff_levels: list[int] = []
    saw_all_week_working_holiday = False
    saw_monday_to_saturday = False
    saw_monday_to_friday = False
    saw_closed_holiday = False
    for rule in rules:
        days = tuple(rule.working_days)
        by_brand[rule.brand_id].append((days, rule.public_holiday_policy))
        staff_levels.append(rule.minimum_staff)
        if days == tuple(ALL_WEEK) and rule.public_holiday_policy == "work":
            saw_all_week_working_holiday = True
        if days == tuple(MON_SAT) and SUNDAY not in days:
            saw_monday_to_saturday = True
        if days == tuple(MON_FRI):
            saw_monday_to_friday = True
        if rule.public_holiday_policy == "closed":
            saw_closed_holiday = True
        if any(day < MONDAY or day > SUNDAY for day in days):
            raise RuntimeError(f"Working days are outside Monday..Sunday: {days}.")
    if not (saw_all_week_working_holiday and saw_monday_to_saturday and saw_monday_to_friday and saw_closed_holiday):
        raise RuntimeError("Brand calendars are missing one of the required weekday or holiday patterns.")
    if not any(len(set(signatures)) > 1 for signatures in by_brand.values()):
        raise RuntimeError("At least one brand needs different calendars for different processes.")
    if staff_levels.count(1) <= staff_levels.count(2) or 2 not in staff_levels:
        raise RuntimeError("Minimum staff should be 1 for most rules and 2 for some rules.")

    leave_statuses = set(session.scalars(select(LeaveRequest.status)).all())
    if "approved" not in leave_statuses or "pending" not in leave_statuses:
        raise RuntimeError(f"Leave sample must include approved and pending. Found {leave_statuses}.")
    holiday_count = session.scalar(select(func.count()).select_from(Holiday))
    if holiday_count is None or not 5 <= holiday_count <= 8:
        raise RuntimeError(f"Expected 5 to 8 holidays, found {holiday_count}.")


def seed_database(session: Session) -> None:
    """Insert or update the sample organization.

    The caller commits. Nothing is committed here so a test can roll the
    session back, and so the command-line helper can commit exactly once.
    Pods are saved first, then employees, then pod leads.
    """
    _check_seed_constants()
    legacy_brand_names = [legacy for legacy, _ in BRAND_NAMES.values()]
    legacy_pod_names = [legacy for legacy, _ in POD_NAMES.values()]
    if session.scalar(select(Brand.id).where(Brand.name.in_(legacy_brand_names)).limit(1)) is not None or (
        session.scalar(select(Pod.id).where(Pod.name.in_(legacy_pod_names)).limit(1)) is not None
    ):
        raise ValueError("This workspace has legacy catalog names. Use the demo-name update utility instead of reseeding.")
    pods = _seed_pods(session)
    employees = _seed_employees(session, pods)
    _assign_pod_leads(session, pods, employees)
    processes = _seed_processes(session)
    brands = _seed_brands(session, pods)
    _seed_rules(session, brands, processes)
    _seed_assignments(session, employees, brands, processes)
    _seed_weekly_off_preferences(session, employees)
    _seed_holidays(session)
    _seed_leave_requests(session, employees)
    _seed_comp_offs(session, employees)
    session.flush()
    _assert_seed_invariants(session)


def print_seed_summary(session: Session) -> None:
    """Print the counts requested for a quick check after seeding."""
    pods = session.scalar(select(func.count()).select_from(Pod))
    employees = session.scalar(select(func.count()).select_from(Employee))
    brands = session.scalar(select(func.count()).select_from(Brand))
    processes = session.scalar(select(func.count()).select_from(Process))
    assignments = session.scalar(select(func.count()).select_from(EmployeeAssignment))
    resource_counts = _brand_employee_counts(session)
    single = sum(1 for count in resource_counts.values() if count == 1)
    multi = sum(1 for count in resource_counts.values() if count >= 2)

    print("Seed summary")
    print(f"Pods: {pods}")
    print(f"Employees: {employees}")
    print(f"Brands: {brands}")
    print(f"Processes: {processes}")
    print(f"Assignments: {assignments}")
    print(f"Single-resource brands: {single}")
    print(f"Multi-resource brands: {multi}")


def main() -> None:
    """Create tables if needed, load the sample, and print the summary."""
    init_db()
    with get_db_session() as session:
        seed_database(session)
        print_seed_summary(session)


if __name__ == "__main__":
    main()
