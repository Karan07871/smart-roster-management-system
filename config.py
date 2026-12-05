"""Configuration for the Smart Roster Management System.

The app uses a local SQLite file so it can run without a separate database
server. The file is created in the project root and is ignored by git.

Override the location before the application starts by setting the
ROSTER_DATABASE_URL environment variable. Tests do this with a temporary
file so they never write to the real roster.db.
"""

from __future__ import annotations

import os
from pathlib import Path

# config.py lives next to app.py, so its folder is the project root.
PROJECT_ROOT = Path(__file__).resolve().parent

# One file keeps setup simple for the internship assessment.
# *.db is already in .gitignore, so this generated file is not committed.
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "roster.db"

# Environment variable name is fixed so every module looks in the same place.
ENV_DATABASE_URL = "ROSTER_DATABASE_URL"


def build_sqlite_url(database_path: Path) -> str:
    """Build a SQLite URL for a file path.

    SQLAlchemy expects forward slashes in the URL, including on Windows.
    """
    return "sqlite:///" + database_path.resolve().as_posix()


def get_database_url() -> str:
    """Return the database URL, using the environment variable when it is set."""
    override = os.getenv(ENV_DATABASE_URL)
    if override:
        return override
    return build_sqlite_url(DEFAULT_DATABASE_PATH)
