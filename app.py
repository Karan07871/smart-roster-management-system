"""Streamlit entry point for RosterIQ."""

from base64 import b64encode
from pathlib import Path

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from workforce_ui.bootstrap import app_database
from workforce_ui.catalog import assignments, brands, employees, leave, working_rules
from workforce_ui.common import begin_page, load_design_system, log_database_error, planning_period
from workforce_ui.planning import conflicts, dashboard, planner
from workforce_ui.data import using_engine
from workforce_ui.intelligence import analytics_page, risk_page, scenario_simulator

LOGO = Path(__file__).with_name("workforce_ui") / "rosteriq.svg"
TAGLINE = "Intelligent Workforce Planning"
st.set_page_config(page_title=f"RosterIQ | {TAGLINE}", page_icon=str(LOGO), layout="wide",
                   initial_sidebar_state="expanded")

PAGES = {
    "Dashboard": ("Workforce overview", dashboard),
    "Employees and pods": ("Employees and pods", employees),
    "Brands and processes": ("Brands and processes", brands),
    "Assignments": ("Employee assignments", assignments),
    "Working rules": ("Working rules", working_rules),
    "Leave management": ("Leave management", leave),
    "Roster planner": ("Roster planner", planner),
    "Conflicts and validation": ("Conflicts and validation", conflicts),
    "Workforce analytics": ("Workforce analytics", analytics_page),
    "Risk radar": ("Risk radar", risk_page),
    "Scenario simulator": ("Scenario simulator", scenario_simulator),
}

try:
    engine, demo = app_database()
except (SQLAlchemyError, ValueError) as error:
    log_database_error("initialize workspace", error)
    st.error("RosterIQ could not initialize the database. Check the workspace configuration.")
    st.stop()

GROUP_STARTS = {"Dashboard": "Overview", "Employees and pods": "Workforce management",
                "Roster planner": "Roster operations", "Workforce analytics": "Intelligence"}
ICONS = ("space_dashboard", "group", "inventory_2", "assignment_ind", "rule", "event_busy",
         "calendar_month", "fact_check", "monitoring", "radar", "science")
NAV_ICONS = dict(zip(PAGES, ICONS))


def nav_label(page):
    group = GROUP_STARTS.get(page)
    label = f":material/{NAV_ICONS[page]}: {page.title().replace(' And ', ' & ')}"
    return f"**{group}** {label}" if group else label


load_design_system()
with st.sidebar:
    logo_uri = "data:image/svg+xml;base64," + b64encode(LOGO.read_bytes()).decode("ascii")
    st.html(f'<div class="sr-brand"><img class="sr-logo" src="{logo_uri}" alt="">'
            f'<div><strong class="sr-wordmark">Roster<span>IQ</span></strong><small>{TAGLINE}</small></div></div>')
    destination = st.radio("Workspace", list(PAGES), key="workspace_page",
                           format_func=nav_label, label_visibility="collapsed", width="stretch")
    period = planning_period(demo=demo)
    st.html(f'<div class="sr-footer">{"RosterIQ demo · Synthetic data" if demo else "RosterIQ local workspace"}'
            '<br>Built for the DATASTRAW internship assessment</div>')

title, page = PAGES[destination]
section = GROUP_STARTS.get(destination, {
    "Conflicts and validation": "Roster operations", "Risk radar": "Intelligence", "Scenario simulator": "Intelligence",
}.get(destination, "Workforce management"))
begin_page(title, section, {
    "Dashboard": "Plan smarter. Allocate better. Operate seamlessly.",
    "Employees and pods": "Manage employees, work limits and pod leads.",
    "Brands and processes": "Maintain the client and process catalog.",
    "Assignments": "Define who can cover each brand and process.",
    "Working rules": "Set operating days, shifts, staffing and holidays.",
    "Leave management": "Review leave, preferred days off and earned credits.",
    "Roster planner": "Build and review the monthly staffing plan.",
    "Conflicts and validation": "Investigate saved roster findings and approve targeted repairs.",
    "Workforce analytics": "Understand workload, staffing coverage and the checks behind the saved plan.",
    "Risk radar": "Identify capacity gaps, single points of failure and potential backups.",
    "Scenario simulator": "Compare hypothetical operating changes on an isolated monthly plan.",
}[destination], period=period, demo=demo, show_period=destination != "Dashboard")
try:
    with using_engine(engine):
        page(period)
except SQLAlchemyError as error:
    log_database_error("render page", error)
    st.error("RosterIQ could not read the configured database. Check its availability and try again.")
