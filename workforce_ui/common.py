"""Shared Streamlit controls and presentation helpers."""

from calendar import month_name
from dataclasses import dataclass
from datetime import date
from html import escape
import logging
from pathlib import Path

import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


@dataclass(frozen=True)
class Period:
    year: int
    month: int
    region: str

    @property
    def label(self):
        return f"{month_name[self.month]} {self.year}"


def planning_period(*, demo=False):
    today = date(2026, 12, 1) if demo else date.today()
    st.caption("Planning period")
    left, right = st.columns([.8, 1.45], gap="small")
    year = left.number_input("Year", 1900, 9998, today.year, step=1)
    month = right.selectbox("Month", range(1, 13), index=today.month - 1, format_func=lambda m: month_name[m])
    region = st.text_input("Holiday region", "IN", max_chars=20, help="Use the same region code as the holiday records.")
    return Period(year, month, region.strip().upper() or "IN")


def load_design_system():
    st.html(Path(__file__).with_name("smartroster.css"))


def begin_page(title, section, description, *, period, demo, show_period=True):
    mode = "RosterIQ demo" if demo else "Local workspace"
    toolbar = f"{period.label} · {period.region} · {mode}" if show_period else mode
    st.html(
        f'<header class="sr-heading"><div class="sr-heading-meta">'
        f'<span class="sr-context">{escape(section)}</span><span class="sr-toolbar">{escape(toolbar)}</span></div>'
        f'<h1>{escape(title)}</h1><p>{escape(description)}</p></header>'
    )
    if message := st.session_state.pop("notification", None):
        level, content = message
        getattr(st, level)(content)


def section_heading(title, description=""):
    support = f"<p>{escape(description)}</p>" if description else ""
    st.html(f'<div class="sr-section"><h2>{escape(title)}</h2>{support}</div>')


def notify(content, *, level="success"):
    st.session_state["notification"] = (level, content)
    st.rerun()


def perform(action, success):
    """Run an explicit mutation and rerender only after it commits."""
    try:
        result = action()
    except (ValueError, PermissionError) as error:
        st.error(str(error))
    except SQLAlchemyError as error:
        log_database_error("save change", error)
        st.error("The change could not be saved. Check for duplicate records or try again.")
    else:
        notify(success(result) if callable(success) else success)


def log_database_error(operation, error):
    # SQLAlchemy exception text can include bound values and database URLs.
    logging.getLogger("smartroster").error(
        "Database operation failed (%s, %s)", operation, type(error).__name__,
    )


def table(rows, empty="No records match the current selection."):
    if len(rows):
        frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
        statuses = [column for column in ("Status", "Credit status", "Classification") if column in frame]
        if statuses:
            palettes = {
                "Active": "#065f46;background:#ecfdf5", "Approved": "#065f46;background:#ecfdf5",
                "Pending": "#92400e;background:#fffbeb", "Rejected": "#991b1b;background:#fef2f2",
                "Inactive": "#475569;background:#f1f5f9", "Single-resource": "#3730a3;background:#eef2ff",
                "Multi-resource": "#155e75;background:#ecfeff",
            }
            frame = frame.style.map(lambda value: f"color:{palettes[value]};font-weight:600;"
                                    if value in palettes else "", subset=statuses)
        st.dataframe(frame, hide_index=True, width="stretch")
    else:
        st.info(empty)


def select_id(label, names, *, current=None, optional=False, empty_label="All", key=None):
    options = ([None] if optional else []) + list(names)
    index = options.index(current) if current in options else (0 if options else None)
    return st.selectbox(label, options, index=index, format_func=lambda value: names.get(value, empty_label), key=key)


def record_picker(label, names, *, key):
    return select_id(label, names, optional=True, empty_label="Add new", key=key)


METRIC_ICONS = {
    "Active employees": "employees",
    "Active brands": "brands",
    "Operational pods": "pods",
    "Coverage": "coverage",
    "Uncovered positions": "shortage",
    "Hard errors": "rules",
}


def metrics(*items, notes=None, coverage_ratio=None):
    key = items[0][0].lower().replace(" ", "-")
    with st.container(key=f"kpis-{key}"):
        for column, (label, value) in zip(st.columns(len(items)), items):
            if notes is None:
                column.metric(label, value, border=True)
                continue
            with column.container(key=f"kpi-detail-{label.lower().replace(' ', '-')}", gap="small"):
                st.metric(label, value)
                symbol = METRIC_ICONS.get(label)
                icon = f'<span class="sr-kpi-icon sr-kpi-{symbol}" aria-hidden="true"></span>' if symbol else ""
                progress = ""
                if label == "Coverage" and coverage_ratio is not None:
                    progress = f'<progress class="sr-progress" max="1" value="{coverage_ratio:.6f}" aria-label="Staffing coverage"></progress>'
                tone = " success" if label == "Hard errors" and value == 0 else ""
                st.html(f'<span class="sr-metric-note{tone}">{escape(notes[label])}{progress}{icon}</span>')


def csv_bytes(frame: pd.DataFrame) -> bytes:
    # Spreadsheet applications may execute formula-like text cells on open.
    def escape(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    return frame.map(escape).to_csv(index=False).encode("utf-8-sig")
