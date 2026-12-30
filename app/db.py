"""PostgreSQL connection, schema initialization, seeding, and reservation CRUD (Day 16)."""

import csv
import logging
import os
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from app.config import get_client_config
from app.tools import reservation_tools as read_tools

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TABLES_CSV = DATA_DIR / "tables.csv"
RESERVATIONS_CSV = DATA_DIR / "reservations.csv"
_DEFAULT_TABLES_CSV = TABLES_CSV
_DEFAULT_RESERVATIONS_CSV = RESERVATIONS_CSV

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS app_metadata (
    key VARCHAR(64) PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS langgraph_checkpoints (
    thread_id VARCHAR(128) NOT NULL,
    checkpoint_ns VARCHAR(128) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    parent_checkpoint_id VARCHAR(128),
    type VARCHAR(64) NOT NULL,
    checkpoint BYTEA NOT NULL,
    metadata_type VARCHAR(64),
    metadata BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
);

ALTER TABLE langgraph_checkpoints
ADD COLUMN IF NOT EXISTS metadata_type VARCHAR(64);

CREATE TABLE IF NOT EXISTS langgraph_writes (
    thread_id VARCHAR(128) NOT NULL,
    checkpoint_ns VARCHAR(128) NOT NULL DEFAULT '',
    checkpoint_id VARCHAR(128) NOT NULL,
    task_id VARCHAR(128) NOT NULL,
    idx INTEGER NOT NULL,
    channel VARCHAR(128) NOT NULL,
    type VARCHAR(64) NOT NULL,
    value BYTEA NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);

CREATE TABLE IF NOT EXISTS telegram_updates (
    update_id BIGINT PRIMARY KEY,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS tables (
    table_id VARCHAR(16) PRIMARY KEY,
    capacity INTEGER NOT NULL CHECK (capacity >= 1),
    section VARCHAR(32) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS reservations (
    reservation_id UUID PRIMARY KEY,
    guest_name VARCHAR(120) NOT NULL,
    guest_phone VARCHAR(24) NOT NULL,
    party_size INTEGER NOT NULL CHECK (party_size >= 1),
    booking_time TIMESTAMPTZ NOT NULL,
    table_id VARCHAR(16) NOT NULL REFERENCES tables(table_id),
    status VARCHAR(32) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    special_requests TEXT,
    approval_required BOOLEAN NOT NULL DEFAULT FALSE,
    approved_by VARCHAR(64),
    approved_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS reservation_reminders (
    reservation_id UUID PRIMARY KEY REFERENCES reservations(reservation_id) ON DELETE CASCADE,
    channel VARCHAR(32) NOT NULL,
    sent_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def get_database_url() -> str:
    """Return configured DATABASE_URL without logging secrets."""
    return os.getenv("DATABASE_URL", "").strip()


def is_database_configured() -> bool:
    """Return True when DATABASE_URL is configured."""
    return bool(get_database_url())


def is_production_env() -> bool:
    """Return True when running in production mode."""
    return os.getenv("APP_ENV", "").strip().lower() == "production"


def get_connection() -> psycopg.Connection[Any]:
    """Open a PostgreSQL connection using DATABASE_URL."""
    db_url = get_database_url()
    if not db_url:
        raise ValueError("DATABASE_URL is not configured.")
    return psycopg.connect(db_url, connect_timeout=5)


def wait_for_db(max_attempts: int = 10, delay_seconds: float = 1.0) -> bool:
    """Wait until PostgreSQL accepts connections, returning True if ready."""
    if not is_database_configured():
        return False
    for attempt in range(1, max_attempts + 1):
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    return True
        except Exception:
            logger.warning("postgres_wait_attempt_failed", extra={"attempt": attempt})
            if attempt < max_attempts:
                time.sleep(delay_seconds)
    return False


def init_schema_and_seed(
    *,
    tables_csv: Path | None = None,
    reservations_csv: Path | None = None,
    allow_client_reset: bool | None = None,
) -> dict[str, int]:
    """Initialize PostgreSQL schema and safely seed initial data.

    In production (APP_ENV=production), destructive table/reservation resets and
    synthetic reservation seeding are strictly disabled.
    """
    cfg = get_client_config()
    prod = is_production_env()
    t_path = tables_csv or (
        TABLES_CSV if TABLES_CSV != _DEFAULT_TABLES_CSV else cfg.tables_csv
    )
    r_path = reservations_csv or (
        RESERVATIONS_CSV
        if RESERVATIONS_CSV != _DEFAULT_RESERVATIONS_CSV
        else cfg.reservations_csv
    )
    client_key = f"{cfg.restaurant_name}|{t_path.name}"
    seeded = {"tables_inserted": 0, "reservations_inserted": 0}
    can_reset = (not prod) if allow_client_reset is None else (allow_client_reset and not prod)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
            cur.execute(
                "SELECT value FROM app_metadata WHERE key = 'active_client_config'"
            )
            row = cur.fetchone()
            previous_client = row[0] if row else None
            if previous_client is not None and previous_client != client_key:
                if prod:
                    raise RuntimeError(
                        f"Production database is bound to '{previous_client}' and cannot be "
                        f"destructively reset to '{client_key}'."
                    )
                if can_reset:
                    # Safe non-production client-specific reset so Client A and Client B tables never mix.
                    cur.execute("DELETE FROM reservations")
                    cur.execute("DELETE FROM tables")

            seed_tables = True
            if prod:
                cur.execute("SELECT COUNT(*) FROM tables")
                count_row = cur.fetchone()
                if count_row and int(count_row[0]) > 0:
                    seed_tables = False

            seeded_table_ids: set[str] = set()
            if seed_tables and t_path.exists():
                with t_path.open(newline="", encoding="utf-8-sig") as fh:
                    for row_data in csv.DictReader(fh):
                        tid = row_data["table_id"].strip()
                        seeded_table_ids.add(tid)
                        raw_active = row_data.get("is_active")
                        is_active = (
                            True
                            if raw_active is None or not raw_active.strip()
                            else raw_active.strip().lower() == "true"
                        )
                        cur.execute(
                            """
                            INSERT INTO tables (table_id, capacity, section, is_active)
                            VALUES (%s, %s, %s, %s)
                            ON CONFLICT (table_id) DO NOTHING
                            """,
                            (
                                tid,
                                int(row_data["capacity"]),
                                row_data["section"].strip(),
                                is_active,
                            ),
                        )
                        seeded["tables_inserted"] += cur.rowcount

            if not prod and r_path.exists():
                with r_path.open(newline="", encoding="utf-8-sig") as fh:
                    for row_data in csv.DictReader(fh):
                        tid = row_data["table_id"].strip()
                        if seeded_table_ids and tid not in seeded_table_ids:
                            continue
                        cur.execute(
                            """
                            INSERT INTO reservations (
                                reservation_id, guest_name, guest_phone, party_size,
                                booking_time, table_id, status, created_at, updated_at,
                                special_requests, approval_required, approved_by, approved_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (reservation_id) DO NOTHING
                            """,
                            (
                                row_data["reservation_id"].strip(),
                                row_data["guest_name"].strip(),
                                row_data["guest_phone"].strip(),
                                int(row_data["party_size"]),
                                row_data["booking_time"].strip(),
                                tid,
                                row_data["status"].strip(),
                                row_data["created_at"].strip(),
                                row_data["updated_at"].strip(),
                                row_data["special_requests"].strip() or None,
                                row_data["approval_required"].strip().lower() == "true",
                                row_data["approved_by"].strip() or None,
                                row_data["approved_at"].strip() or None,
                            ),
                        )
                        seeded["reservations_inserted"] += cur.rowcount

            cur.execute(
                """
                INSERT INTO app_metadata (key, value, updated_at)
                VALUES ('active_client_config', %s, NOW())
                ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at
                """,
                (client_key,),
            )
        conn.commit()
    return seeded


def check_database_health() -> tuple[bool, str]:
    """Verify PostgreSQL connectivity via SELECT 1."""
    if not is_database_configured():
        return True, "not_configured"
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True, "connected"
    except Exception:
        logger.warning("postgres_healthcheck_failed")
        return False, "disconnected"


def pg_find_available_tables(
    party_size: int,
    booking_datetime: datetime,
    requested_section: str | None = None,
) -> dict[str, Any]:
    """Query PostgreSQL for active, capacity-matched tables without overlapping blocks."""
    cfg = get_client_config()
    block_duration = cfg.total_block_duration
    requested_end = booking_datetime + block_duration
    overlap_window_start = booking_datetime - block_duration

    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                if requested_section is not None:
                    cur.execute(
                        """
                        SELECT table_id, capacity, section
                        FROM tables
                        WHERE is_active = TRUE AND capacity >= %s AND section = %s
                        ORDER BY table_id
                        """,
                        (party_size, requested_section),
                    )
                else:
                    cur.execute(
                        """
                        SELECT table_id, capacity, section
                        FROM tables
                        WHERE is_active = TRUE AND capacity >= %s
                        ORDER BY table_id
                        """,
                        (party_size,),
                    )
                candidate_tables = cur.fetchall()

                cur.execute(
                    """
                    SELECT DISTINCT table_id
                    FROM reservations
                    WHERE status = 'confirmed'
                      AND booking_time > %s
                      AND booking_time < %s
                    """,
                    (overlap_window_start, requested_end),
                )
                occupied = {row[0] for row in cur.fetchall()}
    except Exception:
        logger.exception("pg_find_available_tables_failed")
        return {
            "ok": False,
            "available": False,
            "tables": [],
            "reason": "Unable to safely check availability due to a database error.",
        }

    available_tables = [
        {
            "table_id": table_id,
            "capacity": int(capacity),
            "section": section,
            "availability_status": "available",
        }
        for table_id, capacity, section in candidate_tables
        if table_id not in occupied
    ]
    return {
        "ok": True,
        "available": bool(available_tables),
        "tables": available_tables,
        "reason": None
        if available_tables
        else "No suitable tables are available for this slot.",
    }


def pg_get_reservation_by_phone(normalized_phone: str) -> dict[str, Any]:
    """Query PostgreSQL for reservations matching normalized phone digits."""
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT r.reservation_id, r.guest_phone, r.booking_time,
                           r.party_size, r.table_id, r.status, t.section
                    FROM reservations r
                    LEFT JOIN tables t ON r.table_id = t.table_id
                    WHERE REGEXP_REPLACE(r.guest_phone, '\\D', '', 'g') = %s
                    ORDER BY r.booking_time ASC
                    """,
                    (normalized_phone,),
                )
                rows = cur.fetchall()
    except Exception:
        logger.exception("pg_get_reservation_by_phone_failed")
        return {
            "ok": False,
            "found": False,
            "reservations": [],
            "error": "Unable to read reservations due to a database error.",
        }

    cfg = get_client_config()
    reservations: list[dict[str, Any]] = []
    for res_id, guest_phone, booking_dt, party_size, table_id, status, section in rows:
        if isinstance(booking_dt, str):
            booking_dt = read_tools._parse_aware_datetime(booking_dt)
        local_dt = booking_dt.astimezone(cfg.timezone)
        reservations.append(
            {
                "reservation_id": str(res_id),
                "guest_phone": guest_phone,
                "reservation_date": local_dt.date().isoformat(),
                "reservation_time": local_dt.strftime("%H:%M"),
                "booking_time": local_dt.isoformat(),
                "party_size": int(party_size),
                "table_id": table_id,
                "status": status,
                "section": section,
            }
        )

    return {
        "ok": True,
        "found": bool(reservations),
        "reservations": reservations,
        "message": (
            f"Found {len(reservations)} reservation(s)."
            if reservations
            else "No reservations found for this phone number."
        ),
    }


def pg_save_reservation(
    *,
    action: str,
    guest_name: str | None,
    guest_phone_digits: str,
    guest_phone_normalized: str,
    party_size: int | None,
    booking_time: str | None,
    table_id: str | None,
    reservation_id: str | None,
    special_requests: str | None,
    now_dt: datetime,
    approval_context: Any,
    requires_approval_fn: Any,
    normalize_booking_time_fn: Any,
    validate_name_fn: Any,
    validate_party_size_fn: Any,
    validate_table_id_fn: Any,
) -> dict[str, Any]:
    """Execute create, update, or cancel against PostgreSQL inside a transaction."""
    try:
        with get_connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    if action == "create":
                        clean_name = validate_name_fn(guest_name, required=True)
                        clean_size = validate_party_size_fn(party_size, required=True)
                        clean_table_id = validate_table_id_fn(table_id, required=True)
                        clean_requests = (
                            special_requests.strip() if special_requests is not None else ""
                        )
                        local_dt, _ = normalize_booking_time_fn(
                            booking_time, require_future=True
                        )

                        cur.execute(
                            "SELECT capacity, is_active FROM tables WHERE table_id = %s FOR UPDATE",
                            (clean_table_id,),
                        )
                        table_row = cur.fetchone()
                        if table_row is None:
                            return {
                                "success": False,
                                "status": "rejected",
                                "reservation_id": None,
                                "message": "The requested table does not exist.",
                            }
                        cap, is_active = int(table_row[0]), bool(table_row[1])
                        if not is_active:
                            return {
                                "success": False,
                                "status": "rejected",
                                "reservation_id": None,
                                "message": "The requested table is inactive.",
                            }
                        if clean_size > cap:
                            return {
                                "success": False,
                                "status": "rejected",
                                "reservation_id": None,
                                "message": "The party size exceeds the selected table's capacity.",
                            }

                        block_duration = get_client_config().total_block_duration
                        cur.execute(
                            """
                            SELECT 1 FROM reservations
                            WHERE table_id = %s AND status = 'confirmed'
                              AND booking_time > %s AND booking_time < %s
                            LIMIT 1
                            """,
                            (
                                clean_table_id,
                                local_dt - block_duration,
                                local_dt + block_duration,
                            ),
                        )
                        if cur.fetchone() is not None:
                            return {
                                "success": False,
                                "status": "rejected",
                                "reservation_id": None,
                                "message": "The selected table is already booked for an overlapping slot.",
                            }

                        sensitive = requires_approval_fn(clean_size, clean_requests)
                        if sensitive and approval_context is None:
                            return {
                                "success": False,
                                "status": "rejected",
                                "reservation_id": None,
                                "message": "Manager approval is required before confirming this reservation.",
                            }

                        new_id = str(uuid.uuid4())
                        cur.execute(
                            """
                            INSERT INTO reservations (
                                reservation_id, guest_name, guest_phone, party_size,
                                booking_time, table_id, status, created_at, updated_at,
                                special_requests, approval_required, approved_by, approved_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                new_id,
                                clean_name,
                                guest_phone_normalized,
                                clean_size,
                                local_dt,
                                clean_table_id,
                                "confirmed",
                                now_dt,
                                now_dt,
                                clean_requests or None,
                                sensitive,
                                approval_context.approved_by if (sensitive and approval_context) else None,
                                approval_context.approved_at if (sensitive and approval_context) else None,
                            ),
                        )
                        return {
                            "success": True,
                            "status": "confirmed",
                            "reservation_id": new_id,
                            "table_id": clean_table_id,
                            "message": "Reservation successfully created.",
                        }

                    # Update or cancel
                    cur.execute(
                        """
                        SELECT reservation_id, guest_name, guest_phone, party_size,
                               booking_time, table_id, status, special_requests
                        FROM reservations
                        WHERE reservation_id = %s
                        FOR UPDATE
                        """,
                        (reservation_id,),
                    )
                    existing = cur.fetchone()
                    if existing is None:
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "Reservation not found.",
                        }

                    (
                        _,
                        cur_name,
                        cur_phone,
                        cur_size,
                        cur_booking_dt,
                        cur_table_id,
                        cur_status,
                        cur_requests,
                    ) = existing
                    stored_digits = read_tools._normalize_phone_number(cur_phone)
                    if stored_digits != guest_phone_digits:
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "Guest phone number does not match this reservation.",
                        }
                    if cur_status == "cancelled":
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "This reservation is already cancelled.",
                        }

                    if action == "cancel":
                        cur.execute(
                            """
                            UPDATE reservations
                            SET status = 'cancelled', updated_at = %s
                            WHERE reservation_id = %s
                            """,
                            (now_dt, reservation_id),
                        )
                        return {
                            "success": True,
                            "status": "cancelled",
                            "reservation_id": reservation_id,
                            "table_id": cur_table_id,
                            "message": "Reservation successfully cancelled.",
                        }

                    # Update
                    updated_name = (
                        validate_name_fn(guest_name, required=True)
                        if guest_name is not None
                        else cur_name
                    )
                    updated_size = (
                        validate_party_size_fn(party_size, required=True)
                        if party_size is not None
                        else int(cur_size)
                    )
                    updated_table = (
                        validate_table_id_fn(table_id, required=True)
                        if table_id is not None
                        else cur_table_id
                    )
                    updated_requests = (
                        special_requests.strip()
                        if special_requests is not None
                        else (cur_requests or "")
                    )
                    if booking_time is not None:
                        updated_dt, _ = normalize_booking_time_fn(
                            booking_time, require_future=True
                        )
                    else:
                        updated_dt = cur_booking_dt.astimezone(get_client_config().timezone)

                    cur.execute(
                        "SELECT capacity, is_active FROM tables WHERE table_id = %s FOR UPDATE",
                        (updated_table,),
                    )
                    t_row = cur.fetchone()
                    if t_row is None or not bool(t_row[1]) or updated_size > int(t_row[0]):
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "Requested table is unavailable or lacks capacity.",
                        }

                    block_duration = get_client_config().total_block_duration
                    cur.execute(
                        """
                        SELECT 1 FROM reservations
                        WHERE table_id = %s AND status = 'confirmed'
                          AND reservation_id <> %s
                          AND booking_time > %s AND booking_time < %s
                        LIMIT 1
                        """,
                        (
                            updated_table,
                            reservation_id,
                            updated_dt - block_duration,
                            updated_dt + block_duration,
                        ),
                    )
                    if cur.fetchone() is not None:
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "The selected table is already booked for an overlapping slot.",
                        }

                    sensitive = requires_approval_fn(updated_size, updated_requests)
                    if sensitive and approval_context is None:
                        return {
                            "success": False,
                            "status": "rejected",
                            "reservation_id": reservation_id,
                            "message": "Manager approval is required before confirming this update.",
                        }

                    cur.execute(
                        """
                        UPDATE reservations
                        SET guest_name = %s, party_size = %s, booking_time = %s,
                            table_id = %s, status = 'confirmed', updated_at = %s,
                            special_requests = %s, approval_required = %s,
                            approved_by = %s, approved_at = %s
                        WHERE reservation_id = %s
                        """,
                        (
                            updated_name,
                            updated_size,
                            updated_dt,
                            updated_table,
                            now_dt,
                            updated_requests or None,
                            sensitive,
                            approval_context.approved_by if (sensitive and approval_context) else None,
                            approval_context.approved_at if (sensitive and approval_context) else None,
                            reservation_id,
                        ),
                    )
                    return {
                        "success": True,
                        "status": "confirmed",
                        "reservation_id": reservation_id,
                        "table_id": updated_table,
                        "message": "Reservation successfully updated.",
                    }
    except Exception as exc:
        if exc.__class__.__name__ == "_RejectedAction":
            return {
                "success": False,
                "status": "rejected",
                "reservation_id": reservation_id,
                "message": str(exc),
            }
        logger.exception("pg_save_reservation_failed", extra={"action": action})
        return {
            "success": False,
            "status": "error",
            "reservation_id": None,
            "message": (
                "I'm sorry, but I couldn't complete your reservation due to a temporary system issue. "
                "Please try again shortly."
            ),
        }
