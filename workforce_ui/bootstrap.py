"""Initialize workspace databases and isolated demonstration sessions."""

import os

import streamlit as st
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from config import DEFAULT_DATABASE_PATH, ENV_DATABASE_URL
from data.seed_data import seed_database
from database import (
    _enable_sqlite_foreign_keys, get_engine, init_db, install_comp_off_schema, install_staffing_override_schema,
)


def create_demo_engine():
    """Create a disposable database with no shared rows or connection pool."""
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _enable_sqlite_foreign_keys)
    init_db(engine)
    install_comp_off_schema(engine)
    install_staffing_override_schema(engine)
    with Session(engine) as session, session.begin():
        seed_database(session)
    return engine


def app_database():
    mode = os.getenv("SMARTROSTER_MODE", "auto").strip().lower()
    if mode not in {"auto", "demo", "workspace"}:
        raise ValueError("SMARTROSTER_MODE must be auto, demo, or workspace.")
    demo = mode == "demo" or (
        mode == "auto" and not os.getenv(ENV_DATABASE_URL) and not DEFAULT_DATABASE_PATH.exists()
    )
    if demo:
        if "demo_engine" not in st.session_state:
            st.session_state.demo_engine = create_demo_engine()
        return st.session_state.demo_engine, True
    engine = get_engine()
    if st.session_state.get("workspace_engine") is not engine:
        init_db(engine)
        st.session_state.workspace_engine = engine
    return engine, False
