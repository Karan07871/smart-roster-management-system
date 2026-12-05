"""Create a seven-sheet monthly report from the same saved-plan metrics as the UI."""

from datetime import datetime
from io import BytesIO
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from engine.validator import Severity, daily_staffing_rows
from engine.workforce import recommended_actions, utilization

NAVY = "0F172A"
INDIGO = "3730A3"
PALE = "EEF2FF"
AMBER = "FEF3C7"
RED = "FEE2E2"


def _fill(color):
    return PatternFill("solid", fgColor=color)


def _sheet(book, name, columns, rows, note):
    ws = book.create_sheet(name)
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = INDIGO
    last_column = len(columns)
    for number, value in ((1, name), (2, note)):
        ws.merge_cells(start_row=number, start_column=1, end_row=number, end_column=last_column)
        cell = ws.cell(number, 1, value)
        cell.font = Font(name="Calibri", bold=number == 1, size=15 if number == 1 else 10,
                         color="FFFFFF" if number == 1 else NAVY)
        cell.fill = _fill(NAVY if number == 1 else PALE)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[number].height = 28 if number == 1 else 27
    ws.append(columns)
    widths = [max(11, len(column) + 3) for column in columns]
    for row_idx, row in enumerate(rows, start=4):
        for col_idx, value in enumerate(row, start=1):
            cell = ws.cell(row_idx, col_idx, value)
            if isinstance(value, str):
                # Store all database and user strings as literal Excel text.
                cell.data_type = "s"
                widths[col_idx - 1] = max(widths[col_idx - 1], min(52, len(value) + 2))
            cell.font = Font(name="Calibri", size=10, color=NAVY)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            if row_idx % 2 == 0:
                cell.fill = _fill("F8FAFC")
            if columns[col_idx - 1] == "Utilization" and value is not None:
                cell.number_format = "0.0%"
        ws.row_dimensions[row_idx].height = 30 if any(isinstance(v, str) and len(v) > 52 for v in row) else 18
    for col_idx, width in enumerate(widths, start=1):
        cell = ws.cell(3, col_idx)
        cell.fill = _fill(INDIGO)
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF", size=10)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(52, width)
    ws.row_dimensions[3].height = 21
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(last_column)}{ws.max_row}"
    return ws


def management_workbook(plan, names, period, risks, *, synthetic, generated_at=None):
    """Return a saved-roster .xlsx snapshot. All inputs are already read from SQLite."""
    generated_at = generated_at or datetime.now(ZoneInfo("Asia/Kolkata"))
    origin = "Synthetic demonstration data" if synthetic else "Workspace data"
    note = f"{period.label} / Region {period.region} / {origin} / Generated {generated_at:%Y-%m-%d %H:%M %Z}"
    demand = sum(need.minimum_staff for need in plan.inputs.demand)
    shortages = plan.assessment.shortages
    missing = sum(shortages.values())
    book = Workbook()
    book.remove(book.active)
    summary = _sheet(book, "Executive Summary", ("Metric", "Value"), [
        ("Roster source", "Saved allocations"),
        ("Required staff positions", demand), ("Covered staff positions", demand - missing),
        ("Uncovered staff positions", missing), ("Staffing coverage", (demand - missing) / demand if demand else None),
        ("Employee allocations", len(plan.rows)),
        ("Hard errors", sum(f.severity == Severity.ERROR for f in plan.assessment.findings)),
        ("Preference violations", sum(f.severity == Severity.INFO for f in plan.assessment.findings)),
    ], note)
    summary["B8"].number_format = "0.0%"
    summary.column_dimensions["B"].width = 50
    _sheet(book, "Monthly Roster", ("Date", "Employee", "Home pod", "Brand pod", "Brand", "Shift", "Processes"), [
        (row.day, names.employees.get(row.employee_id), names.pods.get(names.employee_pods.get(row.employee_id)),
         names.pods.get(names.brand_pods.get(row.brand_id)),
         names.brands.get(row.brand_id), row.shift_name, ", ".join(names.processes.get(p, str(p)) for p in row.process_ids))
        for row in plan.rows
    ], note)
    staffing_columns = ("Date", "Brand", "Process", "Shift", "Required", "Covered", "Uncovered")
    short = _sheet(book, "Staffing Shortages", staffing_columns, [
        tuple(row[column] for column in staffing_columns) for row in daily_staffing_rows(plan.inputs.demand, plan.assessment)
    ], note + " / All operating dates. Filter Uncovered to focus on shortages.")
    people = utilization(plan)
    staff_cols = ("Code", "Employee", "Worked days", "Theoretical capacity", "Utilization", "Remaining capacity",
                  "Approved leave days", "Compensatory leave days")
    capacity = _sheet(book, "Employee Utilization", staff_cols, [tuple(person[col] for col in staff_cols) for person in people],
                      "Utilization = saved days divided by the sum of weekly caps clipped to non-leave days and adjacent commitments.")
    fair_cols = ("Code", "Employee", "Worked days", "Weekend allocations", "Sunday allocations", "Holiday allocations",
                 "Preferred days off", "Preference violations", "Longest in-month streak", "Utilization")
    _sheet(book, "Fairness Metrics", fair_cols, [tuple(person[col] for col in fair_cols) for person in people],
           "Preferences count configured weekdays with or without a saved allocation. Compare workloads in context of work limits and qualifications.")
    risk = _sheet(book, "Brand Risk Analysis",
                  ("Severity", "Evidence class", "Risk", "Brand", "Process", "Affected dates", "Eligible staff", "Highest daily minimum", "Evidence", "Action"),
                  [(r.severity.title(), r.confidence, r.category, r.brand, r.process,
                    ", ".join(d.isoformat() for d in r.dates), r.eligible, r.minimum, r.evidence, r.action) for r in risks], note)
    actions = recommended_actions(risks)
    action_cols = ("Priority", "Brand", "Process", "Business problem", "Evidence", "Recommended action", "Impact", "Approval required")
    _sheet(book, "Recommended Actions", action_cols, [tuple(row[c] for c in action_cols) for row in actions], note)
    if short.max_row >= 4:
        short.conditional_formatting.add(f"G4:G{short.max_row}", CellIsRule(operator="greaterThan", formula=["0"], fill=_fill(AMBER)))
    if capacity.max_row >= 4:
        capacity.conditional_formatting.add(f"E4:E{capacity.max_row}", CellIsRule(operator="greaterThan", formula=["1"], fill=_fill(AMBER)))
    if risk.max_row >= 4:
        risk.conditional_formatting.add(f"A4:A{risk.max_row}", FormulaRule(formula=['A4="Critical"'], fill=_fill(RED)))
    target = BytesIO()
    book.save(target)
    return target.getvalue()
