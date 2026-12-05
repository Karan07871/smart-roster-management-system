"""Dashboard, roster planning, and conflict review views."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date
from dataclasses import replace
from uuid import uuid4
from html import escape

import pandas as pd
import plotly.express as px
import streamlit as st

from database import BrandProcessRule
from engine.conflict_resolver import apply_replacement, recommend_replacements
from engine.scheduler import Allocation, SolverStatus, generate_roster, save_roster
from engine.validator import Severity, daily_staffing_rows, validate_preview
from workforce_ui.common import csv_bytes, metrics, notify, perform, section_heading, select_id, table
from workforce_ui.data import (
    ManualChange, coverage_rows, directory, get_findings, read_all, read_session,
    review_manual, roster_rows, roster_snapshot, save_manual, ui_engine,
)


def _preview(period):
    return st.session_state.get("previews", {}).get(period)


def _store_preview(period, result):
    st.session_state.setdefault("previews", {})[period] = (uuid4().hex, result)


def _numbers(demand, assessment):
    required = sum(need.minimum_staff for need in demand)
    missing = sum(assessment.shortages.values())
    return required, missing, f"{(required - missing) / required:.1%}" if required else "—"


def _findings_frame(findings, names):
    return [{
        "Date": finding.day,
        "Employee": names.employees.get(finding.employee_id, ""),
        "Brand": names.brands.get(finding.brand_id, ""),
        "Process": names.processes.get(finding.process_id, ""),
        "Shift": finding.shift_name or "",
        "Conflict type": finding.code.replace("_", " ").title(),
        "Finding": finding.explanation,
        "Suggested action": finding.suggested_action,
        "Window start": finding.window_start,
        "Window end": finding.window_end,
        "Crosses month": finding.crosses_month_boundary,
    } for finding in findings]


INDIGO = "#6366F1"
AMBER = "#D97706"
RED = "#DC2626"


def _chart(figure, key):
    figure.update_layout(
        paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
        font=dict(family="Inter, system-ui, sans-serif", color="#475569", size=12),
        hoverlabel=dict(bgcolor="#0F172A", font_color="white"),
    )
    figure.update_xaxes(gridcolor="#EDF2F7", zeroline=False)
    figure.update_yaxes(gridcolor="#EDF2F7", zeroline=False)
    st.plotly_chart(figure, key=key, width="stretch", config={"displayModeBar": False})


def _open_planner():
    st.session_state.workspace_page = "Roster planner"


def dashboard(period):
    names = directory()
    stored = _preview(period)
    with st.container(key="panel-operations"):
        if stored:
            summary, source_control, action = st.columns([2.45, 1.35, 1.2], vertical_alignment="center")
            source = source_control.radio("Coverage source", ["Saved roster", "Unsaved preview"],
                                          horizontal=True, label_visibility="collapsed",
                                          key=f"dashboard_source_{period}")
        else:
            summary, action = st.columns([3, 1], vertical_alignment="center")
            source = "Saved roster"
        preview = stored[1] if source == "Unsaved preview" else None
        _, rows, demand, assessment, stale, leaves, comp_leave, _, _ = roster_snapshot(
            period, preview, include_calendar=True,
        )
        required, missing, coverage = _numbers(demand, assessment)
        findings = Counter(f.severity for f in assessment.findings)
        if preview:
            status, tone = ("Preview outdated" if stale else "Unsaved preview"), ""
        elif rows:
            status, tone = "Saved roster", " saved"
        else:
            status, tone = "No saved roster", ""
        coverage_summary = f"{required - missing:,} of {required:,} positions covered" if required else "No staffing demand"
        summary.html(
            f'<div class="sr-status-strip"><strong>{escape(period.label)} · {escape(period.region)}</strong>'
            f'<span class="sr-status-pill{tone}">{status}</span><span>{coverage_summary}</span></div>'
        )
        action.button("Review roster" if (rows or preview) else "Plan roster",
                      icon=":material/calendar_month:", type="primary", width="stretch", on_click=_open_planner)

    active_brands = len({need.brand_id for need in demand})
    metrics(("Active employees", names.active_employees), ("Active brands", active_brands),
            ("Operational pods", len(names.pods)), ("Coverage", coverage),
            ("Uncovered positions", missing), ("Hard errors", findings[Severity.ERROR]),
            notes={"Active employees": "Across all pods", "Active brands": "With staffing demand",
                   "Operational pods": "Configured teams", "Coverage": f"{required - missing:,} covered",
                   "Uncovered positions": "This month",
                   "Hard errors": "Rules satisfied" if not findings[Severity.ERROR] else "Needs review"},
            coverage_ratio=(required - missing) / required if required else None)
    if not demand:
        st.info("Configure working rules to see staffing demand.")
        return

    daily = Counter()
    daily_missing = Counter()
    brand_gaps = Counter()
    process_gaps = Counter()
    for need in demand:
        shortage = assessment.shortages.get(need, 0)
        daily[need.day] += need.minimum_staff
        daily_missing[need.day] += shortage
        brand_gaps[need.brand_name] += shortage
        process_gaps[need.process_name] += shortage

    trend_column, donut_column = st.columns([1.85, 1], gap="small")
    with trend_column, st.container(key="panel-daily"):
        section_heading("Coverage by day", "Covered staff positions as a share of daily requirements.")
        trend = px.area([{"Date": day, "Coverage": (total - daily_missing[day]) / total}
                         for day, total in sorted(daily.items())], x="Date", y="Coverage",
                        color_discrete_sequence=[INDIGO])
        trend.update_traces(mode="lines+markers", marker_size=4, fillcolor="#EEF2FF",
                            hovertemplate="%{x|%d %b}<br>%{y:.1%} covered<extra></extra>")
        trend.update_layout(height=225, margin=dict(l=8, r=8, t=13, b=8))
        trend.update_yaxes(tickformat=".0%", range=[0, 1.05], title=None, dtick=.25)
        trend.update_xaxes(title=None, showgrid=False)
        _chart(trend, "coverage_daily")
    with donut_column, st.container(key="panel-donut"):
        section_heading("Staffing mix", f"{required:,} staff positions this month")
        labels = ["Covered", "Uncovered"]
        donut = px.pie(names=labels, values=[required - missing, missing], color=labels,
                       hole=.78, color_discrete_map={"Covered": INDIGO, "Uncovered": AMBER})
        donut.update_traces(sort=False, textinfo="none", hovertemplate="%{label}: %{value:,}<extra></extra>")
        donut.update_layout(height=225, margin=dict(l=8, r=8, t=12, b=8),
                            legend=dict(orientation="h", x=.5, xanchor="center", y=-.06))
        donut.add_annotation(text=coverage, showarrow=False, font_size=24)
        _chart(donut, "coverage_donut")

    comparison, attention = st.columns([1.4, 1], gap="medium")
    with comparison, st.container(key="panel-performance"):
        section_heading("Coverage by operating unit")
        pod_tab, brand_tab = st.tabs(["Pods", "Brands"])
        with pod_tab:
            _coverage_chart(demand, assessment, names, "Pod")
        with brand_tab:
            _coverage_chart(demand, assessment, names, "Brand")
    with attention, st.container(key="panel-attention"):
        section_heading("Operational attention", "Highest uncovered staffing demand in the selected roster.")
        top_brands = [(name, count) for name, count in brand_gaps.most_common(5) if count]
        table([{"Brand": name, "Open positions": count} for name, count in top_brands], "No staffing shortages.")
        if process_gaps and missing:
            name, count = process_gaps.most_common(1)[0]
            st.caption(f"Largest process gap · {name} ({count} positions)")
        away = len(set(leaves) | {employee for employee, _ in comp_leave})
        st.caption(f"{away} employees on approved leave · {len(names.processes)} configured processes")
        section_heading("Validation breakdown")
        severity_rows = [{"Severity": label, "Findings": findings[severity]}
                         for label, severity in (("Hard errors", Severity.ERROR), ("Staffing warnings", Severity.WARNING),
                                                 ("Preference findings", Severity.INFO))]
        chart = px.bar(severity_rows, y="Severity", x="Findings", color="Severity", text="Findings",
                       color_discrete_sequence=[RED, AMBER, INDIGO], orientation="h")
        chart.update_layout(height=166, showlegend=False, yaxis_title=None, xaxis_title=None,
                            margin=dict(l=0, r=15, t=4, b=8))
        chart.update_yaxes(autorange="reversed")
        _chart(chart, "validation_breakdown")
        from workforce_ui.intelligence import operational_summary
        operational_summary(period)


def _coverage_chart(demand, assessment, names, group):
    frame = pd.DataFrame(coverage_rows(demand, assessment, names, group)).sort_values("Coverage", ascending=False)
    chart = px.bar(frame, x=["Covered", "Uncovered"], y=group, orientation="h",
                   color_discrete_sequence=[INDIGO, AMBER],
                   labels={"value": "Staff positions", "variable": "Coverage"},
                   height=min(590, max(245, 23 * len(frame) + 80)), custom_data=["Coverage"])
    chart.update_layout(legend_title_text="", yaxis_title=None, margin=dict(l=0, r=8, t=8, b=10))
    chart.update_yaxes(autorange="reversed", showgrid=False)
    chart.update_traces(hovertemplate="%{y}<br>Positions: %{x}<br>Coverage: %{customdata[0]:.1%}<extra></extra>")
    _chart(chart, f"coverage_chart_{group}")


def planner(period):
    names = directory()
    stored = _preview(period)
    with st.container(key="panel-planning"):
        active = 1
        if stored:
            active = 3 if stored[1].status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE) else 2
        elif st.session_state.get("last_approved_period") == period:
            active = 5
        steps = ("Configure", "Generate", "Review", "Validate", "Save")
        workflow = "".join(
            f'<li{ " aria-current=step" if position == active else ""}><b>{position}</b>{step}</li>'
            for position, step in enumerate(steps, 1)
        )
        st.html(f'<ol class="sr-workflow" aria-label="Roster workflow">{workflow}</ol>')
        context, left, right = st.columns([1.25, 1, 1], vertical_alignment="bottom")
        with context:
            st.html(f'<span class="sr-chip">{escape(period.label)} · {escape(period.region)}</span>')
            st.caption("Set month, year and region in Planning period.")
        with left:
            time_limit = st.number_input("Solver time limit (seconds)", 1, 120, 15,
                                         help="Longer runs have more time to prove optimality.")
        generate = right.button("Generate roster preview", icon=":material/play_arrow:", type="primary", width="stretch")
    if generate:
        with st.spinner("Solving staffing and work constraints…"):
            with read_session() as session:
                try:
                    result = generate_roster(session, period.year, period.month, region=period.region,
                                             time_limit_seconds=time_limit)
                except ValueError as error:
                    st.error(str(error))
                    return
            _store_preview(period, result)
            st.rerun()

    if stored:
        token, preview = stored
        label = preview.status.value.replace("_", " ").title()
        if preview.status in (SolverStatus.OPTIMAL, SolverStatus.FEASIBLE):
            st.info(f"Unsaved preview · {label} · {len(preview.allocations):,} new allocations")
        else:
            st.warning(f"Solver status · {label}. Review fixed roster conflicts or try a longer solve.")
            for issue in preview.issues:
                st.error(issue)
        source = st.radio("Roster source", ["Unsaved preview", "Saved roster"], horizontal=True,
                          key=f"planner_source_{period}")
    else:
        source = "Saved roster"
        st.caption(source)
    selected_preview = stored[1] if source == "Unsaved preview" else None
    baseline, rows, demand, assessment, stale, leaves, comp_leave, preferences, holidays = roster_snapshot(
        period, selected_preview, include_calendar=True,
    )
    required, missing, coverage = _numbers(demand, assessment)
    metrics(("Coverage", coverage), ("Covered positions", required - missing), ("Uncovered positions", missing),
            ("Preference violations", sum(f.severity == Severity.INFO for f in assessment.findings)),
            ("Hard errors", sum(f.severity == Severity.ERROR for f in assessment.findings)))

    if selected_preview is not None:
        with st.container(key="panel-approval"):
            section_heading("Review & approve", "Check exceptions before saving the preview to this workspace.")
            _review_preview(period, token, selected_preview, names, stale)
    with st.container(key="panel-roster"):
        _roster_views(period, source, rows, names, leaves, comp_leave, preferences, holidays, demand, assessment)
    with st.expander("Current staffing gaps", expanded=False):
        table(_findings_frame((f for f in assessment.findings if f.severity == Severity.WARNING), names),
              "All configured staffing requirements are covered.")
    if source == "Saved roster":
        _manual_editor(period, baseline, rows, names)
    else:
        st.caption("Select Saved roster to review and edit persisted allocations.")


def _review_preview(period, token, result, names, stale):
    with read_session() as session:
        report = validate_preview(session, result)
    if stale:
        st.warning("Saved allocations or staffing requirements changed. Generate a fresh preview before saving.")
    errors = [finding for finding in report.findings if finding.severity == Severity.ERROR]
    if errors:
        with st.expander("Preview validation errors", expanded=True):
            table(_findings_frame(errors, names))
    if result.shortages:
        with st.expander("Solver shortage explanations"):
            table([{
                "Date": row.requirement.day, "Brand": row.requirement.brand_name,
                "Process": row.requirement.process_name, "Shift": row.requirement.shift_name,
                "Uncovered": row.missing_staff, "Confirmed causes": " ".join(row.confirmed_causes),
                "Possible causes": " ".join(row.possible_causes),
            } for row in result.shortages])
    if result.allocations and report.is_valid and not stale:
        approved = st.checkbox(
            "I approve saving these new allocations and accept the displayed staffing gaps.",
            key=f"approve_preview_{token}",
        )
        if st.button("Save approved roster", disabled=not approved, type="primary"):
            def save():
                with read_session() as session:
                    if not validate_preview(session, result).is_valid:
                        raise ValueError("The preview now has validation errors. Generate it again.")
                count = save_roster(result, engine=ui_engine())
                st.session_state["previews"].pop(period)
                st.session_state["last_approved_period"] = period
                return count
            perform(save, lambda count: f"Saved {count} allocations.")
    if st.button("Discard preview", key=f"discard_{token}"):
        st.session_state["previews"].pop(period)
        notify("Preview discarded.", level="info")


def _roster_views(period, source, rows, names, leaves, comp_leave, preferences, holidays, demand, assessment):
    section_heading("Roster view", "Inspect allocations by team, brand, process or employee.")
    scope_column, filter_column, layout_column, export_column = st.columns(
        [1, 1.3, 1.5, 1.05], vertical_alignment="bottom",
    )
    scope = scope_column.selectbox("View by", ["Company", "Employee home pod", "Brand operational pod",
                                              "Brand", "Process", "Employee"])
    directories = {"Employee home pod": names.pods, "Brand operational pod": names.pods,
                   "Brand": names.brands, "Process": names.processes, "Employee": names.employees}
    selected = None
    if scope != "Company":
        with filter_column:
            selected = select_id(f"Select {scope.lower()}", directories[scope], key=f"roster_scope_{scope}")
        rows = tuple(row for row in rows if {
            "Employee home pod": selected == names.employee_pods.get(row.employee_id),
            "Brand operational pod": selected == names.brand_pods.get(row.brand_id),
            "Brand": selected == row.brand_id,
            "Process": selected in row.process_ids, "Employee": selected == row.employee_id,
        }[scope])
    if scope == "Employee home pod" and selected is not None:
        st.caption(f"Pod lead: {names.employees.get(names.pod_leads.get(selected), 'Unassigned')}")
    layout = layout_column.radio("Layout", ["Table", "Calendar matrix"], horizontal=True)
    frame = pd.DataFrame(roster_rows(rows, names))
    if not frame.empty:
        export_column.download_button("Download roster CSV", csv_bytes(frame),
                                      file_name=f"rosteriq-{period.year}-{period.month:02}-{source.lower().replace(' ', '-')}.csv",
                                      mime="text/csv", icon=":material/download:")
    if layout == "Table":
        table(frame, "No allocations match this roster view.")
    else:
        people = {row.employee_id for row in rows}
        if scope == "Company":
            people.update(names.employees)
        elif scope == "Employee" and selected is not None:
            people.add(selected)
        elif scope == "Employee home pod":
            people.update(employee for employee, pod in names.employee_pods.items() if pod == selected)
        _calendar_matrix(period, rows, names, people, leaves, comp_leave, preferences, holidays)
    if scope in {"Brand", "Process"}:
        requirements = (need for need in demand if (
            need.brand_id if scope == "Brand" else need.process_id) == selected)
        daily = list(daily_staffing_rows(requirements, assessment))
        section_heading("Daily staffing coverage", "Operating dates and staffed positions for this selection.")
        table(daily, "No operating requirements match this selection.")
        if daily:
            st.download_button("Download daily staffing CSV", csv_bytes(pd.DataFrame(daily)),
                               file_name=f"rosteriq-staffing-{period.year}-{period.month:02}.csv", mime="text/csv")


def _calendar_matrix(period, rows, names, people, leaves, comp_leave, preferences, holidays):
    if not people:
        st.info("No employees match this calendar view.")
        return
    by_day = {(row.employee_id, row.day): row for row in rows}
    day_count = monthrange(period.year, period.month)[1]
    dates = [date(period.year, period.month, day) for day in range(1, day_count + 1)]
    labels = {"working": "Working", "conflict": "Work / Leave conflict", "leave": "Approved leave", "comp": "Compensatory leave",
              "preferred": "Preferred off", "empty": "Unallocated"}
    matrix = []
    for person in sorted(people, key=lambda item: names.employees[item]):
        cells = [f"<th scope='row'>{escape(names.employees[person])}</th>"]
        for day in dates:
            row = by_day.get((person, day))
            on_leave = (person, day) in comp_leave or any(
                start <= day <= end for start, end in leaves.get(person, ())
            )
            if row:
                state = "conflict" if on_leave else "working"
                title = ", ".join(names.processes.get(process, str(process)) for process in row.process_ids)
                content = (f"<strong>{escape(row.shift_name)}</strong>"
                           f"<small>{escape(names.brands[row.brand_id])}</small>")
                if on_leave:
                    content = "<strong>Leave conflict</strong>" + content
            elif on_leave:
                state, content = ("comp", "Comp leave") if (person, day) in comp_leave else ("leave", "Leave")
            elif (person, day.weekday()) in preferences:
                state, content = "preferred", "Preferred off"
            else:
                state, content = "empty", "—"
            tooltip = title if row else labels[state]
            if day in holidays:
                tooltip += " · Public holiday"
            weekend = " weekend" if day.weekday() > 4 else ""
            cells.append(f"<td class='{state}{weekend}' title='{escape(tooltip, quote=True)}'>{content}</td>")
        matrix.append("<tr>" + "".join(cells) + "</tr>")
    legend = " ".join(f"<span class='{state}'>{label}</span>" for state, label in labels.items())
    headers = "".join(f"<th scope='col' class='{'weekend' if day.weekday() > 4 else ''}'>"
                      f"<small>{day:%a}</small>{day:%d}"
                      + ("<small>Public holiday</small>" if day in holidays else "") + "</th>" for day in dates)
    st.html(
        "<div class='roster-legend'>" + legend + "</div>"
        "<div class='roster-scroll' tabindex='0' aria-label='Scrollable monthly roster'>"
        "<table class='roster-grid' aria-label='Monthly roster grid'>"
        "<thead><tr><th scope='col'>Employee</th>" + headers + "</tr></thead>"
        "<tbody>" + "".join(matrix) + "</tbody></table></div>"
    )


def _manual_editor(period, baseline, rows, names):
    with st.expander("Add or edit a saved allocation"):
        rules = read_all(BrandProcessRule)
        if not names.employees or not rules:
            st.info("Employees and working rules are required before editing allocations.")
            return
        choices = {index: f"{row.day} · {names.employees.get(row.employee_id)} · {names.brands.get(row.brand_id)} · {row.shift_name}"
                   for index, row in enumerate(rows)}
        selected = select_id("Allocation to edit", choices, optional=True,
                             empty_label="Add new allocation", key=f"manual_pick_{period}")
        old = rows[selected] if selected is not None else None
        form_key = f"manual_{period}_{old}"
        left, right = st.columns(2)
        with left:
            employee = select_id("Allocation employee", names.employees, current=old.employee_id if old else None,
                                 key=f"{form_key}_employee")
        brand_options = {key: label for key, label in names.brands.items() if any(r.brand_id == key for r in rules)}
        with right:
            brand = select_id("Allocation brand", brand_options, current=old.brand_id if old else None,
                              key=f"{form_key}_brand")
        shifts = sorted({rule.shift_name for rule in rules if rule.brand_id == brand})
        shift = right.selectbox("Allocation shift", shifts,
                                index=shifts.index(old.shift_name) if old and old.shift_name in shifts else 0,
                                key=f"{form_key}_{brand}_shift")
        start = date(period.year, period.month, 1)
        end = date(period.year, period.month, monthrange(period.year, period.month)[1])
        day = left.date_input("Allocation date", old.day if old else start, min_value=start, max_value=end,
                              key=f"{form_key}_day")
        process_map = {rule.process_id: names.processes[rule.process_id] for rule in rules
                       if rule.brand_id == brand and rule.shift_name == shift}
        processes = st.multiselect("Processes covered", list(process_map), format_func=process_map.__getitem__,
                                   default=[pid for pid in old.process_ids if pid in process_map] if old else [],
                                   key=f"{form_key}_{brand}_{shift}_processes")
        proposed = Allocation(day, employee, brand, shift, tuple(sorted(processes)))
        if st.button("Review manual change", key=f"{form_key}_review"):
            draft = ManualChange(baseline, old, proposed)
            try:
                _, reviewed_gaps = review_manual(period, draft)
            except ValueError as error:
                st.warning(str(error))
                return
            st.session_state["manual_review"] = (period, uuid4().hex, replace(draft, reviewed_gaps=reviewed_gaps))
        reviewed = st.session_state.get("manual_review")
        if not reviewed or (reviewed[0], reviewed[2].previous, reviewed[2].proposed) != (period, old, proposed):
            return
        _, token, change = reviewed
        try:
            errors, gaps = review_manual(period, change)
        except ValueError as error:
            st.warning(str(error))
            return
        if errors:
            st.error("Resolve hard constraint errors before saving.")
            table(_findings_frame(errors, names))
            return
        if gaps != change.reviewed_gaps:
            st.warning("The staffing impact changed. Review the manual edit again before approving.")
            return
        acknowledged = True
        if gaps:
            st.warning("This edit leaves additional staff positions uncovered.")
            table([{"Date": need.day, "Brand": need.brand_name, "Process": need.process_name,
                    "Additional positions uncovered": amount} for need, amount in gaps])
            acknowledged = st.checkbox("I acknowledge the staffing impact.", key=f"manual_gaps_{token}")
        else:
            st.success("The edit passed validation without increasing staffing gaps.")
        approved = st.checkbox("I approve this exact change to the saved roster.", key=f"manual_approve_{token}")
        if st.button("Save validated change", disabled=not (approved and acknowledged), type="primary"):
            def save():
                save_manual(period, change, approved=approved, accept_gaps=acknowledged)
                st.session_state.pop("manual_review", None)
                st.session_state.pop("resolution_report", None)
            perform(save, "Manual allocation saved and revalidated.")


def conflicts(period):
    names = directory()
    st.html(f'<span class="sr-chip">Saved roster · {escape(period.label)} · {escape(period.region)}</span>')
    result = get_findings(period)
    metrics(("Hard errors", sum(f.severity == Severity.ERROR for f in result.findings)),
            ("Staffing gaps", sum(f.severity == Severity.WARNING for f in result.findings)),
            ("Preference findings", sum(f.severity == Severity.INFO for f in result.findings)))
    with st.container(key="panel-conflict-filters"):
        section_heading("Findings", "Filter the saved roster by date or workforce scope.")
        dcol, ecol, bcol, pcol = st.columns(4)
    day = dcol.date_input("Finding date", value=None, min_value=date(period.year, period.month, 1),
                          max_value=date(period.year, period.month, monthrange(period.year, period.month)[1]),
                          key=f"finding_date_{period}")
    with ecol:
        employee = select_id("Finding employee", names.employees, optional=True)
    with bcol:
        brand = select_id("Finding brand", names.brands, optional=True)
    with pcol:
        process = select_id("Finding process", names.processes, optional=True)
    errors, warnings, infos = st.tabs(["Errors", "Staffing warnings", "Preferences"])
    for tab, severity in zip((errors, warnings, infos), (Severity.ERROR, Severity.WARNING, Severity.INFO)):
        with tab:
            table(_findings_frame(
                (finding for finding in result.findings if finding.severity == severity
                 and (day is None or finding.day == day)
                 and (employee is None or finding.employee_id == employee)
                 and (brand is None or finding.brand_id == brand)
                 and (process is None or finding.process_id == process)),
                names,
            ), "No findings match these filters.")

    section_heading("Replacement recommendations", "Review an eligible option before changing saved allocations.")
    if st.button("Find replacements", type="primary"):
        with st.spinner("Checking qualified employees and alternative allocations…"):
            with read_session() as session:
                report = recommend_replacements(session, period.year, period.month, region=period.region)
            st.session_state["resolution_report"] = (period, uuid4().hex, report)
    stored = st.session_state.get("resolution_report")
    if stored is None or stored[0] != period:
        return
    _, token, report = stored
    baseline, _, _, _, _ = roster_snapshot(period)
    if baseline != report.baseline:
        st.warning("The roster changed. Find replacements again before applying an option.")
        return
    gaps = [gap for gap in report.gaps if (day is None or gap.requirement.day == day)
            and (brand is None or gap.requirement.brand_id == brand)
            and (process is None or gap.requirement.process_id == process)]
    if not gaps:
        st.info("No staffing gaps match these filters.")
        return
    gap = st.selectbox("Select staffing gap", gaps, key=f"gap_{token}",
                       format_func=lambda row: f"{row.requirement.day} · {row.requirement.brand_name} · "
                                               f"{row.requirement.process_name} ({row.missing_staff} open)")
    if not gap.options:
        st.warning(gap.explanation)
        return
    candidate = select_id("Replacement employee", names.employees, optional=True)
    options = [option for option in gap.options if candidate is None or option.employee_id == candidate]
    if not options:
        st.info("No replacement options match the employee filter.")
        return
    option = st.selectbox("Replacement option", options, key=f"option_{token}_{gap.requirement}",
                          format_func=lambda item: f"{names.employees.get(item.employee_id, item.employee_code)} · "
                                                  f"{item.strategy.replace('_', ' ')} · {item.projected_work_days} days")
    if option.weekly_off_priority:
        st.caption(f"This option uses a preferred day off (priority {option.weekly_off_priority}).")
    st.caption(
        f"{option.employee_code} is qualified for {gap.requirement.process_name} and passes "
        f"availability, weekly and consecutive work limits. Projected workload: {option.projected_work_days} days. "
        "This change fills one position in the selected gap without adding a shortage elsewhere."
    )
    affected_ids = {row.employee_id for row in option.remove}
    reasons = [f for f in result.findings if f.severity == Severity.ERROR and f.day == gap.requirement.day
               and f.employee_id in affected_ids]
    if reasons:
        table(_findings_frame(reasons, names))
    current_card, proposed_card = st.columns(2)
    with current_card, st.container(key="panel-current-allocation"):
        removed = ", ".join(dict.fromkeys(names.employees.get(row.employee_id, str(row.employee_id))
                                         for row in option.remove)) or "Unallocated position"
        reason = " ".join(dict.fromkeys(item.explanation for item in reasons))
        requirement = f"{gap.requirement.day:%d %b %Y} · {gap.requirement.brand_name} · {gap.requirement.process_name}"
        st.html(f'<div class="sr-compare"><div class="sr-context">Current allocation</div>'
                f'<h3>{escape(removed)}</h3><p>{escape(requirement)}</p>'
                f'<p>{escape(reason or "This staffing requirement is below its minimum.")}</p></div>')
    with proposed_card, st.container(key="panel-proposed-allocation"):
        replacement = names.employees.get(option.employee_id, option.employee_code)
        st.html(f'<div class="sr-compare proposed"><div class="sr-context">Proposed replacement</div>'
                f'<h3>{escape(replacement)}</h3><p>{escape(requirement)}</p>'
                f'<p>Qualified and available · Within work limits · {option.projected_work_days} planned workdays</p></div>')
    affected = ([{"Change": "Remove", **row} for row in roster_rows(option.remove, names)]
                + [{"Change": "Add", **row} for row in roster_rows(option.add, names)])
    table(affected)
    need = gap.requirement
    approval_key = f"resolution_{token}_{need.day}_{need.brand_id}_{need.process_id}_{option.employee_id}"
    approved = st.checkbox("I approve applying the displayed replacement.", key=approval_key)
    if st.button("Apply approved replacement", disabled=not approved, type="primary"):
        def apply():
            apply_replacement(report, gap, option, approved=approved, engine=ui_engine())
            st.session_state.pop("resolution_report")
        perform(apply, "Replacement applied. The saved roster has been revalidated.")
