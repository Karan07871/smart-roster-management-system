"""Workforce catalog, calendar, and leave administration."""

import re
from collections import defaultdict
from datetime import date

import streamlit as st
from sqlalchemy import inspect, select

from database import (
    Brand, BrandProcessRule, CompOff, Employee, EmployeeAssignment, Holiday,
    LeaveRequest, Pod, Process, StaffingOverride, WeeklyOffPreference, validate_working_days,
)
from workforce_ui.common import WEEKDAYS, notify, perform, record_picker, select_id, table
from workforce_ui.data import (
    clean, comp_off_usage, decide_leave, directory, read_all, record_comp_off, save_record, transaction, ui_engine,
)


def _editor(label, records, names, key):
    selected = record_picker(label, names, key=key)
    return next((row for row in records if row.id == selected), None)


def _save(model, row, values, *, check=None):
    save_record(model, row.id if row else None, values, check=check)


def employees(_period):
    names = directory()
    roster, pods = read_all(Employee), read_all(Pod)
    people_tab, pods_tab = st.tabs(["Employees", "Pods and leads"])
    with people_tab:
        employee_actions = st.container()
        left, middle, right = st.columns([2, 1, 1])
        query = left.text_input("Search name, code or email").strip().casefold()
        with middle:
            pod_filter = select_id("Filter by pod", names.pods, optional=True)
        state = right.selectbox("Employee status", ["All", "Active", "Inactive"])
        table([
            {"Code": row.employee_code, "Employee": row.full_name, "Email": row.email,
             "Pod": names.pods.get(row.pod_id), "Status": "Active" if row.is_active else "Inactive",
             "Days per week": row.max_work_days_per_week, "Consecutive days": row.max_consecutive_work_days}
            for row in roster
            if (not query or query in f"{row.full_name} {row.employee_code} {row.email}".casefold())
            and (pod_filter is None or row.pod_id == pod_filter)
            and (state == "All" or row.is_active == (state == "Active"))
        ])
        with employee_actions.expander("Add or edit employee"):
            if not names.pods:
                st.info("Create a pod before adding employees.")
            else:
                row = _editor("Employee to edit", roster, names.employees, "employee_edit")
                if row:
                    st.warning("Changing active status or work limits can invalidate saved allocations. Review Conflicts and validation after saving.")
                with st.form(f"employee_form_{row.id if row else 'new'}"):
                    left, right = st.columns(2)
                    code = left.text_input("Employee code", row.employee_code if row else "", max_chars=10)
                    full_name = right.text_input("Full name", row.full_name if row else "", max_chars=120)
                    email = left.text_input("Email", row.email if row else "", max_chars=255)
                    with right:
                        pod_id = select_id("Employee pod", names.pods, current=row.pod_id if row else None)
                    weekly = left.number_input("Maximum days per week", 1, 7, row.max_work_days_per_week if row else 5)
                    consecutive = right.number_input(
                        "Maximum consecutive days", 1, 7, row.max_consecutive_work_days if row else 5,
                    )
                    active = st.checkbox("Active employee", row.is_active if row else True)
                    if st.form_submit_button("Save employee", type="primary"):
                        def save():
                            email_value = clean(email, "Email").lower()
                            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email_value):
                                raise ValueError("Enter a valid email address.")
                            _save(Employee, row, {
                                "employee_code": clean(code, "Employee code").upper(),
                                "full_name": clean(full_name, "Full name"),
                                "email": email_value, "pod_id": pod_id, "is_active": active,
                                "max_work_days_per_week": weekly, "max_consecutive_work_days": consecutive,
                            }, check=_check_employee)
                        perform(save, "Employee saved.")
    with pods_tab:
        pod_actions = st.container()
        table([
            {"Pod": row.name, "Lead": names.employees.get(row.pod_lead_id, "Unassigned"),
             "Employees": sum(employee.pod_id == row.id for employee in roster)}
            for row in pods
        ])
        with pod_actions.expander("Add or edit pod"):
            row = _editor("Pod to edit", pods, names.pods, "pod_edit")
            eligible = {
                employee.id: names.employees[employee.id] for employee in roster
                if row and employee.pod_id == row.id and employee.is_active
            }
            with st.form(f"pod_form_{row.id if row else 'new'}"):
                name = st.text_input("Pod name", row.name if row else "", max_chars=100)
                lead = select_id("Pod lead", eligible, current=row.pod_lead_id if row else None,
                                 optional=True, empty_label="Unassigned")
                if st.form_submit_button("Save pod", type="primary"):
                    perform(
                        lambda: _save(Pod, row, {"name": clean(name, "Pod name"), "pod_lead_id": lead},
                                      check=_check_pod),
                        "Pod saved.",
                    )


def _check_employee(session, row, values):
    if row.id and (row.pod_id != values["pod_id"] or not values["is_active"]):
        if session.scalar(select(Pod.id).where(Pod.pod_lead_id == row.id)) is not None:
            raise ValueError("Choose another pod lead before moving or deactivating this employee.")


def _check_pod(session, row, values):
    if lead_id := values["pod_lead_id"]:
        lead = session.get(Employee, lead_id)
        if lead is None or not lead.is_active or lead.pod_id != row.id:
            raise ValueError("Select an active employee who belongs to this pod.")


def brands(_period):
    names = directory()
    brand_rows = read_all(Brand)
    process_rows = read_all(Process)
    resources = defaultdict(set)
    for row in read_all(EmployeeAssignment):
        resources[row.brand_id].add(row.employee_id)
    brand_tab, process_tab = st.tabs(["Brands", "Processes"])
    with brand_tab:
        brand_actions = st.container()
        query = st.text_input("Search brands").strip().casefold()
        st.caption("Resource classification counts distinct employees with assignment records for the brand.")
        classifications = {0: "Unassigned", 1: "Single-resource"}
        table([
            {"Brand": row.name, "Pod": names.pods.get(row.pod_id),
             "Assigned employees": len(resources[row.id]),
             "Classification": classifications.get(len(resources[row.id]), "Multi-resource")}
            for row in brand_rows if query in row.name.casefold()
        ])
        with brand_actions.expander("Add or edit brand"):
            if names.pods:
                row = _editor("Brand to edit", brand_rows, names.brands, "brand_edit")
                with st.form(f"brand_form_{row.id if row else 'new'}"):
                    name = st.text_input("Brand name", row.name if row else "", max_chars=120)
                    pod = select_id("Brand pod", names.pods, current=row.pod_id if row else None)
                    if st.form_submit_button("Save brand", type="primary"):
                        perform(lambda: _save(Brand, row, {"name": clean(name, "Brand name"), "pod_id": pod}),
                                "Brand saved.")
            else:
                st.info("Create a pod before adding brands.")
    with process_tab:
        process_actions = st.container()
        query = st.text_input("Search processes").strip().casefold()
        table([{"Process": row.name} for row in process_rows if query in row.name.casefold()])
        with process_actions.expander("Add or edit process"):
            row = _editor("Process to edit", process_rows, names.processes, "process_edit")
            with st.form(f"process_form_{row.id if row else 'new'}"):
                name = st.text_input("Process name", row.name if row else "", max_chars=80)
                if st.form_submit_button("Save process", type="primary"):
                    perform(lambda: _save(Process, row, {"name": clean(name, "Process name")}), "Process saved.")


def assignments(period):
    assignment_actions = st.container()
    names, rows, rules = directory(), read_all(EmployeeAssignment), read_all(BrandProcessRule)
    labels = {
        row.id: f"{names.employees[row.employee_id]} · {names.brands[row.brand_id]} · {names.processes[row.process_id]}"
        for row in rows
    }
    search_col, filter_col, state_col = st.columns([2, 1, 1])
    with filter_col:
        brand_filter = select_id("Filter assignments by brand", names.brands, optional=True)
    state = state_col.selectbox("Assignment status", ["All", "Active", "Inactive"])
    query = search_col.text_input("Search assignments").strip().casefold()
    table([
        {"Employee": names.employees[row.employee_id], "Brand": names.brands[row.brand_id],
         "Process": names.processes[row.process_id], "From": row.effective_from, "Through": row.effective_to,
         "Status": "Active" if row.active else "Inactive"}
        for row in rows
        if (brand_filter is None or row.brand_id == brand_filter) and (state == "All" or row.active == (state == "Active"))
        and query in labels[row.id].casefold()
    ])
    with assignment_actions.expander("Add or edit assignment"):
        if not names.employees or not rules:
            st.info("Add an employee and a working rule before creating assignments.")
            return
        row = _editor("Assignment to edit", rows, labels, "assignment_edit")
        if row:
            st.warning("Changes to the employee, qualification or effective dates can invalidate saved allocations.")
        configured = {rule.id: f"{names.brands[rule.brand_id]} · {names.processes[rule.process_id]}" for rule in rules}
        existing_rule = next((rule.id for rule in rules if row and
                              (rule.brand_id, rule.process_id) == (row.brand_id, row.process_id)), None)
        record_key = row.id if row else "new"
        open_ended = st.checkbox(
            "Open-ended assignment", value=row is None or row.effective_to is None,
            key=f"assignment_open_ended_{record_key}",
        )
        with st.form(f"assignment_form_{record_key}"):
            employee = select_id("Assigned employee", names.employees, current=row.employee_id if row else None)
            rule_id = select_id("Configured brand and process", configured, current=existing_rule)
            start = st.date_input("Effective from", row.effective_from if row else date(period.year, period.month, 1))
            end = None
            if not open_ended:
                end = st.date_input("Effective through", row.effective_to if row else None)
            active = st.checkbox("Active assignment", row.active if row else True)
            if st.form_submit_button("Save assignment", type="primary"):
                def save():
                    if not open_ended and end is None:
                        raise ValueError("Enter an end date or select Open-ended assignment.")
                    if end and end < start:
                        raise ValueError("The end date must be on or after the start date.")
                    rule = next(rule for rule in rules if rule.id == rule_id)
                    _save(EmployeeAssignment, row, {
                        "employee_id": employee, "brand_id": rule.brand_id,
                        "process_id": rule.process_id, "effective_from": start,
                        "effective_to": end, "active": active,
                    }, check=_check_assignment)
                perform(save, "Assignment saved.")


def _check_assignment(session, row, values):
    predicate = (
        EmployeeAssignment.employee_id == values["employee_id"],
        EmployeeAssignment.brand_id == values["brand_id"],
        EmployeeAssignment.process_id == values["process_id"],
    )
    duplicate = session.scalar(select(EmployeeAssignment.id).where(*predicate))
    if duplicate is not None and duplicate != row.id:
        raise ValueError("This employee already has an assignment for that brand and process.")
    if not session.scalar(select(BrandProcessRule.id).where(
        BrandProcessRule.brand_id == values["brand_id"], BrandProcessRule.process_id == values["process_id"],
    )):
        raise ValueError("Configure a working rule before assigning this process.")


def working_rules(period):
    names, rules, holidays = directory(), read_all(BrandProcessRule), read_all(Holiday)
    calendar_tab, override_tab, holiday_tab = st.tabs(["Working calendars", "Staffing overrides", "Regional holidays"])
    with calendar_tab:
        rule_actions = st.container()
        labels = {row.id: f"{names.brands[row.brand_id]} · {names.processes[row.process_id]}" for row in rules}
        brand_filter = select_id("Calendar brand", names.brands, optional=True)
        query = st.text_input("Search working rules").strip().casefold()
        table([
            {"Brand": names.brands[row.brand_id], "Process": names.processes[row.process_id],
             **{day[:3]: "Open" if index in row.working_days else "Closed" for index, day in enumerate(WEEKDAYS)},
             "Shift": row.shift_name, "Default minimum": row.minimum_staff,
             "Public holidays": "Open" if row.public_holiday_policy == "work" else "Closed"}
            for row in rules if (brand_filter is None or row.brand_id == brand_filter)
            and query in labels[row.id].casefold()
        ])
        with rule_actions.expander("Add or edit working rule"):
            if not names.brands or not names.processes:
                st.info("Add a brand and a process before configuring working calendars.")
            else:
                row = _editor("Rule to edit", rules, labels, "rule_edit")
                if row:
                    st.warning("Changing calendars, shifts or staffing minimums can affect an already saved roster.")
                with st.form(f"rule_form_{row.id if row else 'new'}"):
                    if row:
                        st.write(labels[row.id])
                        brand_id, process_id = row.brand_id, row.process_id
                    else:
                        brand_id = select_id("Rule brand", names.brands)
                        process_id = select_id("Rule process", names.processes)
                    days = st.multiselect("Working weekdays", list(range(7)),
                                          default=row.working_days if row else list(range(5)),
                                          format_func=lambda index: WEEKDAYS[index])
                    shift = st.text_input("Shift name", row.shift_name if row else "Day", max_chars=50)
                    minimum = st.number_input("Minimum staff", min_value=1, value=row.minimum_staff if row else 1,
                                              help="Default for operating days without an override.")
                    policy = st.selectbox("Public holiday policy", ["closed", "work"],
                                          index=int(row is not None and row.public_holiday_policy == "work"))
                    if st.form_submit_button("Save working rule", type="primary"):
                        perform(lambda: _save(BrandProcessRule, row, {
                            "brand_id": brand_id, "process_id": process_id, "working_days": validate_working_days(days),
                            "shift_name": clean(shift, "Shift name"), "minimum_staff": minimum,
                            "public_holiday_policy": policy,
                        }), "Working rule saved.")
    with override_tab:
        _staffing_overrides(period, rules, names)
    with holiday_tab:
        holiday_actions = st.container()
        regions = sorted({row.region for row in holidays} | {period.region})
        region = st.selectbox("Filter holiday region", ["All", *regions])
        table([{"Date": row.holiday_date, "Holiday": row.name, "Region": row.region}
               for row in sorted(holidays, key=lambda row: row.holiday_date) if region in ("All", row.region)])
        with holiday_actions.expander("Add or edit holiday"):
            row = _editor("Holiday to edit", holidays, {
                item.id: f"{item.holiday_date} · {item.name} ({item.region})" for item in holidays
            }, "holiday_edit")
            with st.form(f"holiday_form_{row.id if row else 'new'}"):
                day = st.date_input("Holiday date", row.holiday_date if row else date(period.year, period.month, 1))
                name = st.text_input("Holiday name", row.name if row else "", max_chars=120)
                code = st.text_input("Region code", row.region if row else period.region, max_chars=20)
                if st.form_submit_button("Save holiday", type="primary"):
                    perform(lambda: _save(Holiday, row, {
                        "holiday_date": day, "name": clean(name, "Holiday name"), "region": clean(code, "Region").upper(),
                    }), "Holiday saved.")


def _staffing_overrides(period, rules, names):
    st.caption("The calendar and holiday policy decide whether work runs. On operating days, "
               "a date override takes priority over a weekday override, then the default applies.")
    if not inspect(ui_engine()).has_table(StaffingOverride.__tablename__):
        st.info("An authorized workspace migration is required to configure staffing overrides.")
        return
    if not rules:
        st.info("Add a working rule before configuring overrides.")
        return
    rule_id = select_id("Override working rule", {
        rule.id: f"{names.brands[rule.brand_id]} · {names.processes[rule.process_id]}" for rule in rules
    })
    rule = next(rule for rule in rules if rule.id == rule_id)
    st.write(f"Default minimum: {rule.minimum_staff}")
    overrides = [row for row in read_all(StaffingOverride) if row.rule_id == rule_id]
    table([{"Day": row.specific_date.isoformat() if row.specific_date else WEEKDAYS[row.weekday],
            "Minimum staff": row.minimum_staff} for row in overrides], "No overrides for this rule.")
    kind = st.radio("Override type", ["Weekday", "Specific date"], horizontal=True)
    key = (st.selectbox("Override weekday", range(7), format_func=WEEKDAYS.__getitem__)
           if kind == "Weekday" else st.date_input("Override date", date(period.year, period.month, 1)))
    weekday, specific_date = (key, None) if kind == "Weekday" else (None, key)
    if (key if weekday is not None else key.weekday()) not in rule.working_days:
        st.info("This weekday is closed under the current calendar. The override is used only if the process operates.")
    existing = next((row for row in overrides if (row.weekday, row.specific_date) ==
                     (weekday, specific_date)), None)
    with st.form(f"staffing_override_{rule_id}_{key}_{existing.minimum_staff if existing else 'new'}"):
        minimum = st.number_input("Override minimum staff", min_value=1,
                                  value=existing.minimum_staff if existing else rule.minimum_staff)
        if st.form_submit_button("Save staffing override"):
            def save(session):
                row = session.scalar(select(StaffingOverride).filter_by(
                    rule_id=rule_id, weekday=weekday, specific_date=specific_date))
                if row is None:
                    row = StaffingOverride(rule_id=rule_id, weekday=weekday, specific_date=specific_date)
                    session.add(row)
                row.minimum_staff = minimum
            perform(lambda: transaction(save), "Staffing override saved. Review any existing roster preview.")
    if existing is not None:
        token = f"{existing.id}_{existing.minimum_staff}"
        confirmed = st.checkbox("Confirm removal of this override", key=f"remove_override_confirm_{token}")
        if st.button("Remove staffing override", key=f"remove_override_{token}", disabled=not confirmed):
            def remove(session):
                row = session.get(StaffingOverride, existing.id)
                if row is None or row.minimum_staff != existing.minimum_staff:
                    raise ValueError("The override changed. Review it again before removing it.")
                session.delete(row)
            perform(lambda: transaction(remove), "Staffing override removed.")


def leave(period):
    names = directory()
    leave_tab, preference_tab, comp_tab = st.tabs(["Leave requests", "Weekly-off preferences", "Earned comp-off"])
    with leave_tab:
        requests = read_all(LeaveRequest)
        state_col, employee_col = st.columns(2)
        state = state_col.selectbox("Leave status", ["All", "Pending", "Approved", "Rejected"])
        with employee_col:
            employee_filter = select_id("Filter leave by employee", names.employees, optional=True)
        table([
            {"Employee": names.employees[row.employee_id], "From": row.start_date, "Through": row.end_date,
             "Type": row.leave_type, "Status": row.status.title(), "Reason": row.reason}
            for row in sorted(requests, key=lambda row: (row.start_date, row.id), reverse=True)
            if (state == "All" or row.status == state.lower())
            and (employee_filter is None or row.employee_id == employee_filter)
        ])
        if names.employees:
            _leave_form(period, names)
        pending = {row.id: f"{names.employees[row.employee_id]} · {row.start_date} to {row.end_date} · {row.leave_type}"
                   for row in requests if row.status == "pending"}
        if pending:
            with st.expander("Review pending leave"):
                request = select_id("Pending request", pending)
                decision = st.radio("Leave decision", ["Approve", "Reject"], horizontal=True)
                if st.button("Confirm leave decision", type="primary"):
                    result = "approved" if decision == "Approve" else "rejected"
                    _decide(request, result, period.region)
    with preference_tab:
        _preferences(names)
    with comp_tab:
        _compensatory_leave(period, names)


def _compensatory_leave(period, names):
    rows = read_all(CompOff)
    usage = comp_off_usage()
    table([{"Employee": names.employees[row.employee_id], "Earned on": row.comp_off_date,
            "Credit status": row.status.title(), "Leave taken on": (usage or {}).get(row.id)}
           for row in rows])
    if usage is None:
        st.info("This workspace uses the original schema. Recording leave dates requires the optional migration.")
        return
    st.caption("An approved credit can be used once. Only the recorded leave date blocks scheduling.")
    available = {row.id: f"{names.employees[row.employee_id]} · earned {row.comp_off_date}"
                 for row in rows if row.status == "approved" and row.id not in usage}
    if not available:
        st.info("There are no unused approved credits.")
        return
    with st.expander("Record approved compensatory leave"):
        with st.form("record_comp_off"):
            credit = select_id("Approved earned credit", available)
            day = st.date_input("Compensatory leave date", date(period.year, period.month, 1))
            approved = st.checkbox("I approve taking this earned credit on the selected date.")
            if st.form_submit_button("Save compensatory leave", type="primary"):
                def save():
                    if record_comp_off(credit, day, approved=approved):
                        notify("Compensatory leave recorded. A saved allocation now conflicts.", level="warning")
                perform(save, "Compensatory leave recorded.")


def _decide(request, result, region):
    def decide():
        conflicts = decide_leave(request, result, region)
        if conflicts:
            notify(f"Leave approved. {conflicts} saved allocation(s) now conflict. Review Conflicts and validation.",
                   level="warning")
        return conflicts
    perform(decide, f"Leave {result}.")


def _leave_form(period, names):
    with st.expander("Create leave request"):
        with st.form("leave_create"):
            employee = select_id("Requesting employee", names.employees)
            left, right = st.columns(2)
            start = left.date_input("Leave start", date(period.year, period.month, 1))
            end = right.date_input("Leave end", date(period.year, period.month, 1))
            kind = st.text_input("Leave type", max_chars=30)
            reason = st.text_area("Reason")
            if st.form_submit_button("Submit leave request", type="primary"):
                def save():
                    if end < start:
                        raise ValueError("Leave end must be on or after the start date.")
                    _save(LeaveRequest, None, {
                        "employee_id": employee, "start_date": start, "end_date": end,
                        "leave_type": clean(kind, "Leave type"), "reason": clean(reason, "Reason"), "status": "pending",
                    })
                perform(save, "Leave request submitted for review.")


def _preferences(names):
    rows = read_all(WeeklyOffPreference)
    table([{"Employee": names.employees[row.employee_id], "Weekday": WEEKDAYS[row.weekday], "Priority": row.priority}
           for row in rows])
    if not names.employees:
        st.info("Add an employee before setting preferences.")
        return
    with st.expander("Add or edit weekly-off preference"):
        row = _editor("Preference to edit", rows, {
            item.id: f"{names.employees[item.employee_id]} · {WEEKDAYS[item.weekday]}" for item in rows
        }, "preference_edit")
        with st.form(f"preference_form_{row.id if row else 'new'}"):
            employee = select_id("Preference employee", names.employees, current=row.employee_id if row else None)
            weekday = st.selectbox("Preferred day off", range(7), index=row.weekday if row else 0,
                                   format_func=lambda day: WEEKDAYS[day])
            priority = st.number_input("Priority (1 is strongest)", min_value=1, value=row.priority if row else 1)
            if st.form_submit_button("Save preference", type="primary"):
                perform(lambda: _save(WeeklyOffPreference, row, {
                    "employee_id": employee, "weekday": weekday, "priority": priority,
                }), "Weekly-off preference saved.")
        if row and st.checkbox("Confirm removal of this preference", key=f"remove_pref_{row.id}"):
            if st.button("Remove preference", key=f"remove_pref_button_{row.id}"):
                def remove(session):
                    current = session.get(WeeklyOffPreference, row.id)
                    if current is None:
                        raise ValueError("The preference was already removed.")
                    session.delete(current)
                perform(lambda: transaction(remove), "Preference removed.")
