"""Add compensatory usage support to a backed-up workspace database."""

import argparse

from sqlalchemy import inspect

from database import get_engine, install_comp_off_schema


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-backed-up", action="store_true", required=True,
                        help="Confirm authorization and an existing database backup.")
    parser.parse_args()
    engine = get_engine()
    if not inspect(engine).has_table("comp_offs"):
        parser.error("The configured database has no existing comp_offs table.")
    install_comp_off_schema(engine)
    print("Compensatory leave storage is available.")


if __name__ == "__main__":
    main()
