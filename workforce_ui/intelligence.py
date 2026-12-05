"""Streamlit interface for monthly workforce decision support."""

from calendar import monthrange
from dataclasses import replace
from datetime import date

import pandas as pd
import plotly.express as px
import streamlit as st

from engine.scenarios import DemandChange, Qualification, Scenario, Unavailability, requirement_changes, run_scenario
from engine.workforce import backup_candidates, coverage, explain_requirement, recommended_actions, risk_radar, utilization, workforce
from workforce_ui.common import WEEKDAYS, section_heading, select_id, table
from workforce_ui.data import directory, read_session, ui_engine


def _workspace(period):
    with read_session() as session:
        return workforce(session, period.year, period.month, period.region)


def _rule_labels(plan):
    return {key: f"{rule.brand.name} · {rule.process.name}" for key, rule in plan.inputs.rules.items()}


def _need_label(need):
    return f"{need.day:%d %b} · {need.brand_name} · {need.process_name} · {need.shift_name}"


def _open(page):
    st.session_state.workspace_page = page


def operational_summary(period):
    risks = risk_radar(_workspace(period), as_of=date.today())
    if risks:
        top = risks[0]
        st.caption(f"{top.severity.title()} · {top.brand} · {top.process}")
        st.caption(f"{top.evidence} {top.action}")
        st.button("Open Risk Radar", on_click=_open, args=("Risk radar",))


def _scenario_key(period):
    return f"intel_scenario_{period}"


def _test_qualification(period, employee, need):
    key = _scenario_key(period)
    scenario = st.session_state.get(key, Scenario())
    qualification = Qualification(employee, need.brand_id, need.process_id)
    if qualification not in scenario.qualifications:
        st.session_state[key] = replace(scenario, qualifications=scenario.qualifications + (qualification,))
    st.session_state.pop(f"{key}_result", None)
    _open("Scenario simulator")


def scenario_simulator(period):
    st.warning("Simulation only. Changes and results have no save or apply action.")
    st.caption("Use Planning period in the sidebar. Both solves replan this month and retain adjacent-month commitments.")
    plan = _workspace(period)
    names = directory()
    rules = _rule_labels(plan)
    key = _scenario_key(period)
    scenario = st.session_state.get(key, Scenario())
    if not rules or not names.employees:
        st.info("Add employees and working rules before running a scenario.")
        return
    with st.container(key="panel-scenario-controls"):
        section_heading("Scenario assumptions")
        availability, requirements, qualifications = st.tabs(["Unavailability", "Staffing & calendar", "Qualification"])
        first, last = date(period.year, period.month, 1), date(period.year, period.month, monthrange(period.year, period.month)[1])
        with availability, st.form("scenario_absence"):
            employees = st.multiselect("Unavailable employees", list(names.employees), format_func=names.employees.__getitem__)
            dates = st.date_input("Unavailable dates", (first, first), min_value=first, max_value=last)
            if st.form_submit_button("Add absence"):
                if not employees or len(dates) != 2:
                    st.error("Select employees and both dates.")
                else:
                    scenario = replace(scenario, unavailable=scenario.unavailable + tuple(Unavailability(e, *dates) for e in employees))
        with requirements, st.form("scenario_demand"):
            rule = st.selectbox("Brand and process", rules, format_func=rules.__getitem__)
            increase = st.number_input("Additional staff per operating day", min_value=0, max_value=100, value=0)
            days = st.multiselect("Add operating weekdays", range(7), format_func=lambda d: WEEKDAYS[d])
            if st.form_submit_button("Add rule change"):
                if not increase and not days:
                    st.error("Choose a staffing increase or at least one weekday.")
                else:
                    scenario = replace(scenario, demand=scenario.demand + (DemandChange(*rule, increase, tuple(days)),))
        with qualifications, st.form("scenario_qualification"):
            employee = select_id("Employee to qualify", names.employees)
            rule = st.selectbox("Qualification target", rules, format_func=rules.__getitem__)
            if st.form_submit_button("Add qualification"):
                changes = tuple(dict.fromkeys((*scenario.qualifications, Qualification(employee, *rule))))
                scenario = replace(scenario, qualifications=changes)
    if scenario != st.session_state.get(key, Scenario()):
        st.session_state[key] = scenario
        st.session_state.pop(f"{key}_result", None)

    changes = ([f"{names.employees.get(x.employee_id, x.employee_id)} unavailable {x.start:%d %b}–{x.end:%d %b}"
                for x in scenario.unavailable]
               + [f"{rules.get((x.brand_id, x.process_id), 'Removed rule')} · +{x.increase} staff · "
                  + (", ".join(WEEKDAYS[d] for d in x.extra_weekdays) or "calendar unchanged") for x in scenario.demand]
               + [f"{names.employees.get(x.employee_id, x.employee_id)} → "
                  f"{rules.get((x.brand_id, x.process_id), 'Removed rule')}" for x in scenario.qualifications])
    table([{"Queued changes": label} for label in changes], "Add at least one change to run a what-if scenario.")
    left, middle, right = st.columns([1, 1, 1], vertical_alignment="bottom")
    seconds = left.selectbox("Seconds per solve", [5, 10, 20], index=1)
    if middle.button("Run simulation", type="primary", disabled=not changes, width="stretch"):
        with st.spinner("Solving baseline and scenario on a disposable SQLite snapshot…", show_time=True):
            try:
                st.session_state[f"{key}_result"] = run_scenario(
                    ui_engine(), period.year, period.month, period.region, scenario, time_limit=seconds,
                )
            except ValueError as error:
                st.error(str(error))
    if right.button("Reset scenario", width="stretch"):
        st.session_state.pop(key, None)
        st.session_state.pop(f"{key}_result", None)
        st.rerun()
    if result := st.session_state.get(f"{key}_result"):
        _scenario_report(result, names)


def _scenario_report(result, names):
    panels = [item for item in (result.saved, result.baseline, result.retained, result.simulated) if item]
    section_heading("Scenario outcomes")
    table([{"Plan": row.label, "Solver": row.status.value.title() if row.status else "Not solved",
            "Coverage": f"{row.covered / row.required:.1%}" if row.covered is not None and row.required else "—",
            "Demand": row.required, "Covered": row.covered, "Uncovered": row.uncovered,
            "Hard errors": row.hard_errors, "Preference violations": row.preferences,
            "Employee allocations": len(row.allocations) if row.allocations is not None else None} for row in panels])
    st.caption("Feasible means an incumbent was found. Optimality has not been proven for that run. "
               "A dash means the metric is unavailable. The retained plan is the saved roster, or the baseline solve if no roster was saved.")
    figures = [{"Plan": row.label, "Covered": row.covered, "Uncovered": row.uncovered}
               for row in panels if row.covered is not None]
    if figures:
        chart = px.bar(figures, x="Plan", y=["Covered", "Uncovered"], color_discrete_sequence=["#6366F1", "#D97706"])
        st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
    changes = requirement_changes(result.baseline, result.simulated)
    tab1, tab2 = st.tabs(["Affected requirements", "Workload distribution"])
    with tab1:
        st.caption(f"{len({x['Brand'] for x in changes})} affected brands · {len({x['Process'] for x in changes})} affected processes. "
                   "Coverage can move between dates when solutions tie or a run times out.")
        table(changes[:150], "No dated staffing differences to compare.")
    with tab2:
        table([{"Employee": label, **{row.label: row.workload[employee] if row.allocations is not None else None
                                     for row in panels}} for employee, label in names.employees.items()])


def _risk_rows(risks):
    return [{"Severity": r.severity.title(), "Evidence class": r.confidence, "Risk": r.category,
             "Brand": r.brand, "Process": r.process, "Affected dates": ", ".join(d.isoformat() for d in r.dates),
             "Eligible employees": r.eligible,
             "Highest daily minimum": r.minimum, "Operational impact / evidence": r.evidence,
             "Recommended action": r.action} for r in risks]


def risk_page(period):
    plan = _workspace(period)
    risks = risk_radar(plan, as_of=date.today())
    names = directory()
    left, right = st.columns(2)
    with left:
        brand = select_id("Risk brand", names.brands, optional=True)
    with right:
        severity = st.selectbox("Risk priority", ["All", "Critical", "High", "Moderate", "Low"])
    filtered = [r for r in risks if (brand is None or r.brand_id == brand)
                and (severity == "All" or r.severity == severity.lower())]
    radar, backups, actions = st.tabs(["Ranked risks", "Cross-training", "Manager actions"])
    with radar:
        section_heading("Staffing risk radar")
        st.caption("Critical: mathematical staffing bound. High: single point of failure, repeated gap or unstaffable upcoming absence. "
                   "Moderate: competing commitments or an upcoming absence with sufficient eligible staff. "
                   "Low: staff at or one day below a work limit. Eligible counts use the daily minimum, "
                   "or distinct qualified employees for weekly-capacity risks.")
        table(_risk_rows(filtered), "No risks match these filters.")
    with backups:
        dependent = {(r.brand_id, r.process_id) for r in filtered if r.category == "Single qualified employee"}
        needs = [n for n in plan.inputs.demand if (n.brand_id, n.process_id) in dependent or
                 ((brand is None or brand == n.brand_id) and n in plan.assessment.shortages)]
        if not needs:
            st.info("No dependent or uncovered requirements in the selected scope.")
        else:
            need = st.selectbox("Requirement to cover", needs, format_func=_need_label)
            options = backup_candidates(plan, need)
            table([{key: value for key, value in row.items() if key != "employee_id"} for row in options],
                  "No candidate passed the current-date checks.")
            trainable = {r["employee_id"]: r["Employee"] for r in options if r["Qualification"] != "Currently qualified"}
            if trainable:
                candidate = select_id("Candidate to simulate", trainable)
                st.button("Test hypothetical qualification", on_click=_test_qualification, args=(period, candidate, need))
    with actions:
        table(recommended_actions(filtered), "No recommendations for the selected scope.")


def analytics_page(period):
    plan = _workspace(period)
    names = directory()
    capacity, fairness, explain, export = st.tabs(["Utilization", "Fairness", "Explain coverage", "Excel report"])
    with capacity:
        pcol, ecol, bcol, ccol = st.columns(4)
        with pcol:
            pod = select_id("Analytics pod", names.pods, optional=True)
        with ecol:
            employee = select_id("Analytics employee", names.employees, optional=True)
        with bcol:
            brand = select_id("Analytics brand", names.brands, optional=True)
        with ccol:
            process = select_id("Analytics process", names.processes, optional=True)
    def in_scope(brand_id, process_id):
        return (brand is None or brand_id == brand) and (process is None or process_id == process)
    scoped_needs = [n for n in plan.inputs.demand if in_scope(n.brand_id, n.process_id)
                    and (pod is None or names.brand_pods.get(n.brand_id) == pod)]
    scoped_staff = {p for p, b, pid in plan.inputs.assignments if in_scope(b, pid)}
    all_people = utilization(plan)
    people = [r for r in all_people if (pod is None or r["pod_id"] == pod) and (employee is None or r["employee_id"] == employee)
              and ((brand is None and process is None) or r["employee_id"] in scoped_staff)]
    with capacity:
        st.caption("Utilization = saved worked days ÷ theoretical capacity. The denominator is the sum of weekly limits "
                   "clipped to monthly non-leave days after adjacent commitments. It excludes qualification and streak constraints.")
        st.caption("Brand and process filters select the employee cohort. Coverage is a staffing measure across the selected operation, independent of the employee filter.")
        columns = ["Employee", "Worked days", "Theoretical capacity", "Utilization", "Remaining capacity",
                   "Approved leave days", "Compensatory leave days"]
        ordered = sorted(people, key=lambda r: r["Utilization"] if r["Utilization"] is not None else -1, reverse=True)
        if people:
            utilization_chart, workload_chart = st.columns([1.2, 1])
            with utilization_chart:
                section_heading("Highest utilization")
                top = [r for r in ordered if r["Utilization"] is not None][:8]
                if top:
                    chart = px.bar(top, x="Utilization", y="Employee", orientation="h",
                                   hover_data=["Worked days", "Theoretical capacity"],
                                   color_discrete_sequence=["#6366F1"])
                    chart.update_xaxes(tickformat=".0%", title=None)
                    chart.update_yaxes(autorange="reversed", title=None)
                    chart.update_layout(height=260, margin=dict(t=8, r=8, b=12, l=8))
                    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
                else:
                    st.info("No employees in this scope have a nonzero capacity denominator.")
            with workload_chart:
                section_heading("Worked days distribution")
                chart = px.histogram(people, x="Worked days", labels={"count": "Employees"},
                                     color_discrete_sequence=["#6366F1"])
                chart.update_traces(xbins=dict(size=1), marker_line_width=1, marker_line_color="#EEF2FF")
                chart.update_yaxes(title="Employees", rangemode="tozero")
                chart.update_layout(height=260, margin=dict(t=8, r=8, b=12, l=8))
                st.plotly_chart(chart, width="stretch", config={"displayModeBar": False})
        table([{key: (f"{r[key]:.1%}" if key == "Utilization" and r[key] is not None else r[key])
                for key in columns} for r in ordered], "No employees match these filters.")
        section_heading("Coverage & allocation distribution")
        pod_counts = {}
        person_ids = {r["employee_id"] for r in people}
        for row in plan.rows:
            if row.employee_id not in person_ids or not any(in_scope(row.brand_id, pid) for pid in row.process_ids):
                continue
            name = names.pods.get(names.brand_pods.get(row.brand_id), "Unknown")
            if pod is None or names.brand_pods.get(row.brand_id) == pod:
                pod_counts[name] = pod_counts.get(name, 0) + 1
        table([{"Operating pod": pod_name, "Saved allocations": count} for pod_name, count in sorted(pod_counts.items())])
        group1, group2 = st.columns(2)
        with group1:
            section_heading("Brand coverage")
            table(coverage(plan, scoped_needs, lambda n: n.brand_name))
        with group2:
            section_heading("Process coverage")
            table(coverage(plan, scoped_needs, lambda n: n.process_name))
    with fairness:
        st.caption("Uses the Utilization filters. Preferred days off are calendar preference days without a saved allocation. "
                   "Different limits and qualifications make identical workloads an unreliable fairness target.")
        fields = ("Employee", "Worked days", "Weekend allocations", "Sunday allocations", "Holiday allocations",
                  "Preferred days off", "Preference violations", "Longest in-month streak", "Theoretical capacity", "Utilization")
        table([{field: f"{r[field]:.1%}" if field == "Utilization" and r[field] is not None else r[field]
                for field in fields} for r in people], "No employees match these filters.")
    with explain:
        if not scoped_needs:
            st.info("No open brand-process requirements in the selected period.")
        else:
            need = st.selectbox("Inspect dated requirement", scoped_needs, format_func=_need_label)
            missing = plan.assessment.shortages.get(need, 0)
            st.info(f"{need.minimum_staff - missing} of {need.minimum_staff} positions covered. "
                    + ("Eligible headcount is below minimum. " if len(plan.inputs.candidates[need]) < need.minimum_staff else "")
                    + "Checks describe this saved plan. Changing allocations may change the results.")
            candidates = explain_requirement(plan, need)
            if employee is not None:
                person = plan.inputs.employees.get(employee)
                candidates = [row for row in candidates if row["Employee"] == person.full_name]
            table(candidates, "No qualification record matches this requirement and employee filter.")
    with export:
        st.caption("Export the full selected month as a seven-sheet management workbook. The page filters remain on screen.")
        if st.button("Prepare Excel report"):
            from engine.workforce_report import management_workbook
            demo = st.session_state.get("demo_engine") is ui_engine()
            st.session_state["workforce_export"] = (period, management_workbook(
                plan, names, period, risk_radar(plan, as_of=date.today()), synthetic=demo,
            ))
        stored = st.session_state.get("workforce_export")
        if stored and stored[0] == period:
            st.download_button("Download Excel report", stored[1], f"rosteriq-workforce-{period.year}-{period.month:02}.xlsx",
                               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
