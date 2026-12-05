"""Recommend local roster repairs and apply one explicitly approved option.

The shared scheduler inputs include approved compensatory usage when installed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, selectinload

from database import RosterEntry, RosterEntryProcess, get_engine
from engine.scheduler import Allocation, StaffingRequirement, _Inputs, _load_inputs
from engine.validator import Severity, _Assessment, _assess


@dataclass(frozen=True)
class ReplacementOption:
    employee_id: int
    employee_code: str
    strategy: str
    projected_work_days: int
    weekly_off_priority: int | None
    remove: tuple[Allocation, ...]
    add: tuple[Allocation, ...]


@dataclass(frozen=True)
class GapRecommendations:
    requirement: StaffingRequirement
    missing_staff: int
    options: tuple[ReplacementOption, ...]
    explanation: str


@dataclass(frozen=True)
class ResolutionReport:
    year: int
    month: int
    region: str
    baseline: tuple[Allocation, ...]
    gaps: tuple[GapRecommendations, ...]


def _change_rows(
    rows: tuple[Allocation, ...], option: ReplacementOption,
) -> tuple[Allocation, ...]:
    removed = set(option.remove)
    if not removed.issubset(rows):
        raise ValueError("An allocation to change is no longer present.")
    return tuple(sorted(tuple(row for row in rows if row not in removed) + option.add))


def _improves_coverage(before: _Assessment, after: _Assessment, need: StaffingRequirement) -> bool:
    return (
        after.shortages.get(need, 0) < before.shortages.get(need, 0)
        and all(missing <= before.shortages.get(other, 0)
                for other, missing in after.shortages.items())
    )


def _check_change(
    inputs: _Inputs, before: _Assessment, need: StaffingRequirement, option: ReplacementOption,
) -> None:
    if any(row.day != need.day for row in option.remove + option.add):
        raise ValueError("A replacement can change allocations only on the selected date.")
    proposed = _change_rows(inputs.existing_in_month, option)
    after = _assess(inputs, proposed)
    old_errors = {finding for finding in before.findings if finding.severity == Severity.ERROR}
    changed_employees = {row.employee_id for row in option.add}
    for finding in after.findings:
        if finding.severity == Severity.ERROR and (
            finding not in old_errors or finding.employee_id in changed_employees
        ):
            employee = inputs.employees.get(finding.employee_id)
            rule = inputs.rules.get((finding.brand_id, finding.process_id))
            context = [employee.employee_code if employee else None, finding.day.isoformat() if finding.day else None]
            if rule is not None:
                context.extend((rule.brand.name, rule.process.name))
            location = " · ".join(item for item in context if item)
            raise ValueError(f"The change fails validation ({location}): {finding.explanation}")
    if not _improves_coverage(before, after, need):
        raise ValueError("The change must reduce the selected shortage without worsening another.")


def _options_for_gap(
    inputs: _Inputs, assessment: _Assessment, need: StaffingRequirement,
    by_employee_day: dict[tuple[int, date], Allocation], month_work: Counter[int],
    short_processes: tuple[StaffingRequirement, ...], conflicts: tuple[Allocation, ...],
) -> tuple[tuple[ReplacementOption, ...], tuple[str, ...]]:
    options = []
    rejections = []
    for employee_id in sorted(inputs.candidates[need]):
        current = by_employee_day.get((employee_id, need.day))
        if current is not None and need.process_id in assessment.valid_processes[current] and (
            current.brand_id, current.shift_name
        ) == (need.brand_id, need.shift_name):
            continue

        process_ids = {
            other.process_id for other in short_processes if employee_id in inputs.candidates[other]
        }
        same_shift = current is not None and (
            current.brand_id, current.shift_name
        ) == (need.brand_id, need.shift_name)
        if same_shift:
            process_ids.update(assessment.valid_processes[current])

        removed = set(conflicts)
        added = [
            replace(row, process_ids=valid)
            for row in conflicts
            if row != current and (valid := assessment.valid_processes[row])
        ]
        if current is not None:
            removed.add(current)
        added.append(Allocation(need.day, employee_id, need.brand_id, need.shift_name, tuple(sorted(process_ids))))

        employee = inputs.employees[employee_id]
        option = ReplacementOption(
            employee_id, employee.employee_code,
            "extend_coverage" if same_shift else "reassign" if current is not None else "assign",
            month_work[employee_id] + int(current is None),
            inputs.preferences.get((employee_id, need.day.weekday())),
            tuple(sorted(removed)), tuple(sorted(added)),
        )
        try:
            _check_change(inputs, assessment, need, option)
        except ValueError as error:
            rejections.append(f"{employee.full_name} ({employee.employee_code}): {error}")
            continue
        options.append(option)
    # A preferred day off is more important than workload. Priority 1 is strongest.
    ranked = tuple(sorted(options, key=lambda option: (
        option.weekly_off_priority is not None,
        -(option.weekly_off_priority or 0),
        option.projected_work_days,
        option.strategy == "reassign",
        option.employee_code,
    )))
    return ranked, tuple(rejections)


def recommend_replacements(
    session: Session, year: int, month: int, *, region: str = "IN",
) -> ResolutionReport:
    """Suggest independent, single-employee repairs for gaps in a saved roster."""
    with session.no_autoflush:
        inputs = _load_inputs(session, year, month, region)
    rows = inputs.existing_in_month
    assessment = _assess(inputs, rows)
    by_employee_day = {(row.employee_id, row.day): row for row in rows}
    month_work = Counter(employee_id for employee_id, _ in by_employee_day)
    short_by_shift = defaultdict(list)
    invalid_by_process = defaultdict(list)
    for need in assessment.shortages:
        short_by_shift[need.day, need.brand_id, need.shift_name].append(need)
    for row, valid in assessment.valid_processes.items():
        for process_id in set(row.process_ids) - set(valid):
            invalid_by_process[row.day, row.brand_id, process_id].append(row)

    reports = []
    for need, missing in assessment.shortages.items():
        shift_key = (need.day, need.brand_id, need.shift_name)
        options, rejections = _options_for_gap(
            inputs, assessment, need, by_employee_day, month_work,
            tuple(short_by_shift[shift_key]),
            tuple(invalid_by_process[need.day, need.brand_id, need.process_id]),
        )
        if options:
            explanation = f"{len(options)} qualified replacement option(s) passed validation."
        elif not inputs.candidates[need]:
            explanation = "No qualified replacement is available."
            exclusions = inputs.exclusions[need]
            if exclusions:
                reasons = ", ".join(f"{count} {reason}" for reason, count in sorted(exclusions.items()))
                explanation += f" Excluded staff: {reasons}."
        else:
            explanation = (
                "No qualified replacement is available through a single-employee change. "
                "Candidates would violate a hard rule or leave other work short."
            )
            if rejections:
                explanation += "\n\n" + "\n\n".join(rejections[:5])
                if len(rejections) > 5:
                    explanation += f"\n\n{len(rejections) - 5} additional candidates failed validation."
        reports.append(GapRecommendations(need, missing, options, explanation))
    return ResolutionReport(year, month, region, inputs.existing, tuple(reports))


def apply_replacement(
    report: ResolutionReport, gap: GapRecommendations, option: ReplacementOption, *,
    approved: bool = False, engine: Engine | None = None,
) -> None:
    """Apply one selected option after human approval and fresh SQLite validation."""
    if approved is not True:
        raise PermissionError("Explicit human approval is required to change the roster.")
    if gap not in report.gaps or option not in gap.options:
        raise ValueError("Select an option from this resolution report.")
    engine = engine if engine is not None else get_engine()
    need = gap.requirement
    with Session(engine) as session, session.begin():
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        inputs = _load_inputs(session, report.year, report.month, report.region)
        if inputs.existing != report.baseline:
            raise ValueError("The roster changed. Generate new replacement recommendations.")
        before = _assess(inputs, inputs.existing_in_month)
        _check_change(inputs, before, need, option)

        affected = {row.employee_id for row in option.remove + option.add}
        existing = {
            row.employee_id: row for row in session.scalars(
                select(RosterEntry).options(selectinload(RosterEntry.processes)).where(
                    RosterEntry.roster_date == need.day,
                    RosterEntry.employee_id.in_(affected),
                )
            )
        }
        changes = {row.employee_id: row for row in option.add}
        for employee_id, entry in existing.items():
            updated = changes.pop(employee_id, None)
            if updated is None:
                session.delete(entry)
                continue
            entry.brand_id = updated.brand_id
            entry.shift_name = updated.shift_name
            old_processes = {link.process_id for link in entry.processes}
            entry.processes[:] = [link for link in entry.processes if link.process_id in updated.process_ids]
            entry.processes.extend(
                RosterEntryProcess(process_id=process_id)
                for process_id in updated.process_ids if process_id not in old_processes
            )
        session.add_all(
            RosterEntry(
                roster_date=row.day, employee_id=row.employee_id, brand_id=row.brand_id,
                shift_name=row.shift_name,
                processes=[RosterEntryProcess(process_id=process_id) for process_id in row.process_ids],
            )
            for row in changes.values()
        )
