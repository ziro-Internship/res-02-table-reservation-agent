"""Safe initial database schema setup and floor-plan seeding CLI."""

from __future__ import annotations

import argparse
from dotenv import load_dotenv

from app.db import init_schema_and_seed, is_database_configured


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="Initialize PostgreSQL schema and seed active client tables safely."
    )
    parser.add_argument(
        "--allow-client-reset",
        action="store_true",
        help="Allow resetting tables/reservations when switching clients in non-production environments.",
    )
    args = parser.parse_args()

    if not is_database_configured():
        print("DATABASE_URL is not configured.")
        return 1

    counts = init_schema_and_seed(allow_client_reset=args.allow_client_reset)
    print(f"Database initialized: {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
