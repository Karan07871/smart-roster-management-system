"""Add staffing override storage to an authorized, backed-up workspace."""

import argparse

from sqlalchemy import inspect

from database import get_engine, install_staffing_override_schema


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-backed-up", action="store_true", required=True,
                        help="Confirm authorization and an existing database backup.")
    parser.parse_args()
    engine = get_engine()
    if not inspect(engine).has_table("brand_process_rules"):
        parser.error("The configured database has no existing brand_process_rules table.")
    install_staffing_override_schema(engine)
    print("Staffing override storage is available.")


if __name__ == "__main__":
    main()
