"""Deterministic workforce intelligence built from scheduler and validator inputs."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from engine.scheduler import Allocation, _Inputs, _assignment_active_on, _load_inputs, _on_approved_leave, _work_windows
from engine.validator import _Assessment, _assess


@dataclass
class Workforce:
    inputs: _Inputs
    assessment: _Assessment
    workdays: dict[int, set[int]]
    allocations: dict[tuple[int, date], Allocation]

    @property
    def rows(self):
        return self.inputs.existing_in_month


def workforce(session, year, month, region):
    inputs = _load_inputs(session, year, month, region)
    days = defaultdict(set)
    for row in inputs.existing:
        days[row.employee_id].add(row.day.toordinal())
    return Workforce(inputs, _assess(inputs, inputs.existing_in_month), days,
                     {(row.employee_id, row.day): row for row in inputs.existing})


def _longest_run(days):
    previous = length = longest = 0
    for day in sorted(days):
        length = length + 1 if day == previous + 1 else 1
        longest = max(longest, length)
        previous = day
    return longest


def _days(value):
    return tuple(date.fromordinal(day) for day in sorted(value))


def _streak_at(worked: set[int], ordinal: int) -> int:
    length = 1
    for direction in (-1, 1):
        day = ordinal + direction
        while day in worked:
            length += 1
            day += direction
    return length


def utilization(plan: Workforce) -> list[dict]:
    """Weekly-cap upper bound adjusted for approved leave and adjacent commitments."""
    inputs = plan.inputs
    rows = []
    for person in inputs.employees.values():
        days = plan.workdays.get(person.id, set())
        span = set(range(inputs.first, inputs.last + 1))
        worked = days & span
        available = {
            day for day in span if person.is_active
            and not _on_approved_leave(inputs.approved_leave.get(person.id, ()), date.fromordinal(day))
            and (person.id, date.fromordinal(day)) not in inputs.compensatory_leave
        }
        capacity = 0
        for start, end, cap, code in _work_windows(inputs, person):
            if code == "weekly_limit":
                window = set(range(start, end))
                reserved = len(window & (days - span))
                capacity += min(len(window & available), max(0, cap - reserved))
        preferred = {d for d in span if (person.id, date.fromordinal(d).weekday()) in inputs.preferences}
        rows.append({"employee_id": person.id, "pod_id": person.pod_id, "Employee": person.full_name,
                     "Code": person.employee_code, "Worked days": len(worked), "Theoretical capacity": capacity,
                     "Utilization": len(worked) / capacity if capacity else None,
                     "Remaining capacity": max(0, capacity - len(worked)),
                     "Weekend allocations": sum(d.weekday() >= 5 for d in _days(worked)),
                     "Sunday allocations": sum(d.weekday() == 6 for d in _days(worked)),
                     "Holiday allocations": sum(d in inputs.holidays for d in _days(worked)),
                     "Preferred days off": len(preferred - worked), "Preference violations": len(preferred & worked),
                     "Longest in-month streak": _longest_run(worked),
                     "Approved leave days": sum(_on_approved_leave(inputs.approved_leave.get(person.id, ()), d)
                                                for d in _days(span)),
                     "Compensatory leave days": sum((person.id, d) in inputs.compensatory_leave for d in _days(span))})
    return rows


def coverage(plan: Workforce, needs, label):
    required, missing = Counter(), Counter()
    for need in needs:
        key = label(need)
        required[key] += need.minimum_staff
        missing[key] += plan.assessment.shortages.get(need, 0)
    return [{"Group": key, "Demand": total, "Covered": total - missing[key], "Uncovered": missing[key],
             "Coverage": (total - missing[key]) / total} for key, total in sorted(required.items())]


def _availability(inputs, employee, day):
    reasons = []
    if not employee.is_active:
        reasons.append("Inactive employee")
    if _on_approved_leave(inputs.approved_leave.get(employee.id, ()), day):
        reasons.append("Approved leave")
    if (employee.id, day) in inputs.compensatory_leave:
        reasons.append("Approved compensatory leave")
    return reasons


def explain_requirement(plan: Workforce, need) -> list[dict]:
    """Current-plan checks for each qualified record. No solver intent is inferred."""
    rule = plan.inputs.rules[(need.brand_id, need.process_id)]
    rows = []
    for (employee_id, brand, process), assignment in plan.inputs.assignments.items():
        if (brand, process) != (need.brand_id, need.process_id):
            continue
        employee = plan.inputs.employees[employee_id]
        existing = plan.allocations.get((employee_id, need.day))
        days = plan.workdays.get(employee_id, set())
        ordinal = need.day.toordinal()
        checks = _availability(plan.inputs, employee, need.day)
        if not _assignment_active_on(assignment, need.day):
            checks.append("Qualification inactive or outside its effective dates")
        if existing and (existing.brand_id, existing.shift_name) != (need.brand_id, need.shift_name):
            checks.append("Competing allocation on this date")
        week = ""
        streak = []
        for start, end, cap, code in _work_windows(plan.inputs, employee):
            if not start <= ordinal < end:
                continue
            used = sum(start <= day < end for day in days)
            proposed = used + int(ordinal not in days)
            if code == "weekly_limit":
                week = f"{used} of {cap} days already allocated"
            else:
                streak.append((used, cap))
            if proposed > cap:
                reason = "Weekly capacity exhausted" if code == "weekly_limit" else "Consecutive-day limit"
                if reason not in checks:
                    checks.append(reason)
        assigned = existing is not None and need.process_id in plan.assessment.valid_processes.get(existing, ()) and (
            existing.brand_id, existing.shift_name
        ) == (need.brand_id, need.shift_name)
        competing = len({(b, p) for (eid, b, p), a in plan.inputs.assignments.items()
                         if eid == employee_id and (b, p) != (brand, process) and _assignment_active_on(a, need.day)})
        rows.append({"Employee": employee.full_name, "Qualification": "Effective" if _assignment_active_on(assignment, need.day) else "Inactive / out of range",
                     "Status": "Assigned" if assigned and not checks else "Blocked in current plan" if checks else "Passes current checks",
                     "Verified checks": "; ".join(checks) if checks else "No direct blocker found",
                     "Working weekdays": ", ".join(("Mon","Tue","Wed","Thu","Fri","Sat","Sun")[d] for d in rule.working_days),
                     "Shift": rule.shift_name, "Weekly workload": week,
                     "Consecutive window": f"{max((used for used, _ in streak), default=0)} of {employee.max_consecutive_work_days}",
                     "Preferred off": (employee_id, need.day.weekday()) in plan.inputs.preferences,
                     "Other effective qualifications": competing})
    return sorted(rows, key=lambda row: (row["Status"], row["Employee"]))


@dataclass(frozen=True)
class Risk:
    severity: str
    confidence: str
    category: str
    brand_id: int
    process_id: int
    brand: str
    process: str
    dates: tuple[date, ...]
    eligible: int
    minimum: int
    evidence: str
    action: str


def risk_radar(plan: Workforce, *, as_of: date) -> list[Risk]:
    inputs = plan.inputs
    groups = defaultdict(list)
    weeks = defaultdict(list)
    gaps = defaultdict(list)
    for need in inputs.demand:
        key = need.brand_id, need.process_id
        need_week = need.day.toordinal() - need.day.weekday()
        weeks[(*key, need_week)].append(need)
        eligible = len(inputs.candidates[need])
        if eligible < need.minimum_staff:
            groups[(*key, "critical", "Proven shortfall", "Daily qualified capacity",
                    "The eligible headcount is below the staffing minimum.",
                    "Qualify additional staff or review staffing demand with the manager.")].append(need)
        all_assigned = {
            employee for (employee, brand, process), assignment in inputs.assignments.items()
            if (brand, process) == key and inputs.employees[employee].is_active
            and _assignment_active_on(assignment, need.day)
        }
        if len(all_assigned) == 1:
            groups[(*key, "high", "Risk indicator", "Single qualified employee",
                    "Only one active qualification is effective on these dates.",
                    "Evaluate a trained backup.")].append(need)
        if need.day >= as_of and any(_availability(inputs, inputs.employees[eid], need.day)
                                     for eid in all_assigned):
            groups[(*key, "high" if eligible < need.minimum_staff else "moderate", "Risk indicator",
                    "Upcoming approved absence", "An effective qualification is affected by approved leave or comp-off.",
                    "Confirm backup coverage before the absence.")].append(need)
        if plan.assessment.shortages.get(need):
            gaps[key].append(need)
    active_commitments = defaultdict(set)
    for (eid, brand, process), assignment in inputs.assignments.items():
        if not inputs.employees[eid].is_active:
            continue
        rule = inputs.rules.get((brand, process))
        if rule:
            active_commitments[eid].add((brand, rule.shift_name, assignment))
    for need in inputs.demand:
        key = need.brand_id, need.process_id
        if any(any((brand, shift) != (need.brand_id, need.shift_name) and _assignment_active_on(a, need.day)
                   for brand, shift, a in active_commitments[eid]) for eid in inputs.candidates[need]):
            groups[(*key, "moderate", "Risk indicator", "Competing commitments",
                    "Some eligible staff also qualify for another brand or shift on these dates.",
                    "Review overlapping commitments before moving staff.")].append(need)
    for key, shortages in gaps.items():
        if len(shortages) >= 3 and plan.rows:
            groups[(*key, "high", "Observed in saved roster", "Recurring shortage",
                    f"The saved plan misses the minimum on {len(shortages)} dates in this month.",
                    "Investigate demand and add qualified cover for repeat gaps.")].extend(shortages)

    risks = []
    for (_, _, severity, confidence, category, evidence, action), needs in groups.items():
        n = needs[0]
        risks.append(Risk(severity, confidence, category, n.brand_id, n.process_id, n.brand_name, n.process_name,
                          tuple(row.day for row in needs), min(len(inputs.candidates[row]) for row in needs),
                          max(row.minimum_staff for row in needs), evidence, action))
    for needs in weeks.values():
        possible_days = Counter(eid for need in needs for eid in inputs.candidates[need])
        upper_bound = sum(min(count, inputs.employees[eid].max_work_days_per_week) for eid, count in possible_days.items())
        demand = sum(n.minimum_staff for n in needs)
        if demand > upper_bound and len(needs) > 1:
            n = needs[0]
            risks.append(Risk("critical", "Proven shortfall", "Weekly qualified capacity", n.brand_id, n.process_id,
                              n.brand_name, n.process_name, tuple(t.day for t in needs), len(possible_days),
                              max(t.minimum_staff for t in needs),
                              f"{demand} positions exceed the generous upper bound of {upper_bound} qualified work-days.",
                              "Review backup qualifications, staffing levels, or hiring needs."))
    near = defaultdict(set)
    for row in plan.rows:
        worked = plan.workdays[row.employee_id]
        ordinal = row.day.toordinal()
        if any(code == "weekly_limit" and start <= ordinal < end and
               sum(start <= day < end for day in worked) >= max(1, cap - 1)
               for start, end, cap, code in _work_windows(inputs, inputs.employees[row.employee_id])) or (
            _streak_at(worked, ordinal) >= max(1, inputs.employees[row.employee_id].max_consecutive_work_days - 1)
        ):
            for pid in row.process_ids:
                near[(row.brand_id, pid)].add(row.day)
    for (brand, process), days in near.items():
        rule = inputs.rules.get((brand, process))
        if rule:
            active = [n for n in inputs.demand if (n.brand_id,n.process_id)==(brand,process) and n.day in days]
            risks.append(Risk("low", "Observed in saved roster", "Employees near work limits", brand, process,
                              rule.brand.name, rule.process.name, tuple(sorted(days)),
                              min((len(inputs.candidates[n]) for n in active), default=0),
                              max((n.minimum_staff for n in active), default=0),
                              "An allocated worker was at or within one day of a weekly or consecutive limit.",
                              "Check individual workload and replacement flexibility."))
    severity_order = {"critical": 0, "high": 1, "moderate": 2, "low": 3}
    return sorted(risks, key=lambda row: (severity_order[row.severity], -len(row.dates), row.brand, row.process))


def backup_candidates(plan: Workforce, need) -> list[dict]:
    """Rank people who can fit this date before proposing any new qualification."""
    inputs = plan.inputs
    target_pod = inputs.rules[(need.brand_id, need.process_id)].brand.pod_id
    dependencies = sorted({
        inputs.employees[eid].full_name for (eid, brand, process), assignment in inputs.assignments.items()
        if (brand, process) == (need.brand_id, need.process_id)
        and inputs.employees[eid].is_active and _assignment_active_on(assignment, need.day)
    })
    rows = []
    ordinal = need.day.toordinal()
    for person in inputs.employees.values():
        if _availability(inputs, person, need.day):
            continue
        existing = plan.allocations.get((person.id, need.day))
        if existing and (existing.brand_id, existing.shift_name) != (need.brand_id, need.shift_name):
            continue
        if existing and need.process_id in plan.assessment.valid_processes.get(existing, ()):
            continue
        days = plan.workdays.get(person.id, set())
        if any(sum(start <= d < end for d in days) + int(ordinal not in days) > cap
               for start, end, cap, _ in _work_windows(inputs, person) if start <= ordinal < end):
            continue
        qualified = person.id in inputs.candidates[need]
        related = sum(eid == person.id and process == need.process_id and brand != need.brand_id
                      and _assignment_active_on(assignment, need.day)
                      for (eid, brand, process), assignment in inputs.assignments.items())
        same_pod = person.pod_id == target_pod
        if not qualified and not related and not same_pod:
            continue
        rows.append({"employee_id": person.id, "Employee": person.full_name,
                     "Coverage dependency": ", ".join(dependencies) or "No effective qualified employee",
                     "Qualification": "Currently qualified" if qualified else "Training and authorization required",
                     "Same pod": same_pod, "Other effective qualifications for process": related,
                     "Monthly worked days": sum(inputs.first <= d <= inputs.last for d in days),
                     "Potential": "One position on this date if staffing remains short; verify in a scenario."})
    return sorted(rows, key=lambda row: (row["Qualification"] != "Currently qualified",
                                        -row["Other effective qualifications for process"], not row["Same pod"],
                                        row["Monthly worked days"], row["Employee"]))


def recommended_actions(risks: list[Risk]) -> list[dict]:
    """One action per risk type and requirement, ranked by transparent severity."""
    seen = set()
    actions = []
    for row in risks:
        key = row.brand_id, row.process_id, row.category
        if key in seen:
            continue
        seen.add(key)
        actions.append({"Priority": row.severity.title(), "Brand": row.brand, "Process": row.process,
                        "Business problem": row.category, "Evidence": row.evidence,
                        "Recommended action": row.action, "Affected dates": len(row.dates),
                        "Impact": "Run a scenario to estimate improvement", "Approval required": "Yes"})
    return actions
