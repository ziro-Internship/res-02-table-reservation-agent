"""Read-only reservation lookup and table-availability tools."""

import csv
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import ClientConfig, get_client_config

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
RESERVATIONS_CSV = DATA_DIR / "reservations.csv"
TABLES_CSV = DATA_DIR / "tables.csv"
_DEFAULT_RESERVATIONS_CSV = RESERVATIONS_CSV
_DEFAULT_TABLES_CSV = TABLES_CSV

INDIA_TIMEZONE = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
SLOT_DURATION = timedelta(minutes=90)
OPENING_TIME = time(11, 0)
CLOSING_TIME = time(23, 0)
ALLOWED_SECTIONS = ("indoor", "outdoor", "AC", "family", "private_dining")
ALLOWED_STATUSES = ("confirmed", "cancelled", "pending_approval")
PHONE_NUMBER_PATTERN = re.compile(r"^\+?[0-9\s().-]+$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PATTERN = re.compile(r"^\d{2}:\d{2}$")


def _read_csv(path: Path, required_columns: set[str]) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"{path.name} is missing its header row.")
        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError(f"{path.name} contains duplicate column names.")
        missing_columns = required_columns.difference(reader.fieldnames)
        if missing_columns:
            columns = ", ".join(sorted(missing_columns))
            raise ValueError(f"{path.name} is missing required columns: {columns}.")

        rows: list[dict[str, str]] = []
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{path.name} contains a malformed row at line {line_number}.")
            rows.append({key: value or "" for key, value in row.items()})
        return rows


def _normalize_phone_number(phone_number: str) -> str | None:
    if not isinstance(phone_number, str):
        return None
    value = phone_number.strip()
    if not value or not PHONE_NUMBER_PATTERN.fullmatch(value):
        return None
    digits = re.sub(r"\D", "", value)
    if not 7 <= len(digits) <= 15:
        return None
    return digits


def _parse_aware_datetime(value: str) -> datetime:
    normalized_value = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized_value)
    if parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone offset")
    return parsed


def _active_tables_csv(cfg: ClientConfig) -> Path:
    return TABLES_CSV if TABLES_CSV != _DEFAULT_TABLES_CSV else cfg.tables_csv


def _active_reservations_csv(cfg: ClientConfig) -> Path:
    return (
        RESERVATIONS_CSV
        if RESERVATIONS_CSV != _DEFAULT_RESERVATIONS_CSV
        else cfg.reservations_csv
    )


def _validate_within_operating_hours(
    local_dt: datetime, cfg: ClientConfig
) -> tuple[bool, str | None]:
    """Check that local_dt + slot_duration fits inside configured weekday hours."""
    slot_duration = cfg.slot_duration

    def _fits_shift(shift_date: date) -> bool:
        hours = cfg.hours_for_date(shift_date)
        if hours is None:
            return False
        opening_dt = datetime.combine(shift_date, hours.open_time, tzinfo=cfg.timezone)
        close_date = shift_date + timedelta(days=1) if hours.is_overnight else shift_date
        closing_dt = datetime.combine(close_date, hours.close_time, tzinfo=cfg.timezone)
        return opening_dt <= local_dt and local_dt + slot_duration <= closing_dt

    if _fits_shift(local_dt.date()):
        return True, None

    prev_date = local_dt.date() - timedelta(days=1)
    prev_hours = cfg.hours_for_date(prev_date)
    if prev_hours is not None and prev_hours.is_overnight and _fits_shift(prev_date):
        return True, None

    today_hours = cfg.hours_for_date(local_dt.date())
    if today_hours is None:
        return False, f"{cfg.restaurant_name} is closed on {local_dt.strftime('%A')}."
    return (
        False,
        f"Reservations must start at or after {today_hours.open_time.strftime('%H:%M')} "
        f"and finish by {today_hours.close_time.strftime('%H:%M')} ({cfg.timezone_name}).",
    )


def _parse_tables(
    rows: list[dict[str, str]],
    allowed_sections: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    tables: list[dict[str, Any]] = []
    seen_table_ids: set[str] = set()
    active_sections = (
        allowed_sections
        if allowed_sections is not None
        else get_client_config().booking_rules.sections
    )
    sections = {section.casefold(): section for section in active_sections}

    for row_number, row in enumerate(rows, start=2):
        table_id = row["table_id"].strip()
        if not table_id:
            raise ValueError(f"tables.csv has an empty table_id at line {row_number}.")
        if table_id in seen_table_ids:
            raise ValueError(f"tables.csv has a duplicate table_id at line {row_number}.")
        seen_table_ids.add(table_id)

        try:
            capacity = int(row["capacity"])
        except ValueError as exc:
            raise ValueError(f"tables.csv has an invalid capacity at line {row_number}.") from exc
        if capacity < 1:
            raise ValueError(f"tables.csv has a non-positive capacity at line {row_number}.")

        section = sections.get(row["section"].strip().casefold())
        if section is None:
            raise ValueError(f"tables.csv has an invalid section at line {row_number}.")

        raw_active = row.get("is_active")
        if raw_active is None or not raw_active.strip():
            active_value = "true"
        else:
            active_value = raw_active.strip().casefold()
        if active_value not in {"true", "false"}:
            raise ValueError(f"tables.csv has an invalid is_active value at line {row_number}.")

        tables.append(
            {
                "table_id": table_id,
                "capacity": capacity,
                "section": section,
                "is_active": active_value == "true",
            }
        )
    return tables


def get_reservation_by_phone(phone_number: str) -> dict[str, Any]:
    """Return all reservations for a phone number, including historical and cancelled bookings."""
    normalized_phone = _normalize_phone_number(phone_number)
    if normalized_phone is None:
        return {
            "ok": False,
            "found": False,
            "reservations": [],
            "error": "Enter a valid phone number containing 7 to 15 digits.",
        }

    from app.db import is_database_configured, pg_get_reservation_by_phone

    if is_database_configured():
        return pg_get_reservation_by_phone(normalized_phone)

    cfg = get_client_config()
    try:
        rows = _read_csv(
            _active_reservations_csv(cfg),
            {
                "reservation_id",
                "guest_phone",
                "party_size",
                "booking_time",
                "table_id",
                "status",
            },
        )
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        return {
            "ok": False,
            "found": False,
            "reservations": [],
            "error": f"Unable to read the reservation dataset: {exc}",
        }

    warnings: list[str] = []
    table_sections: dict[str, str] = {}
    try:
        table_rows = _read_csv(_active_tables_csv(cfg), {"table_id", "capacity", "section"})
        table_sections = {
            table["table_id"]: table["section"]
            for table in _parse_tables(table_rows, cfg.booking_rules.sections)
        }
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        warnings.append(f"Seating sections could not be loaded: {exc}")

    reservations: list[tuple[datetime, dict[str, Any]]] = []
    for row_number, row in enumerate(rows, start=2):
        row_phone = _normalize_phone_number(row.get("guest_phone", ""))
        if row_phone is None:
            warnings.append(f"Reservation row {row_number} has an invalid phone number.")
            continue
        if row_phone != normalized_phone:
            continue

        reservation_id = row["reservation_id"].strip()
        table_id = row["table_id"].strip()
        status = row["status"].strip()
        try:
            uuid.UUID(reservation_id)
            party_size = int(row["party_size"])
            if party_size < 1:
                raise ValueError("party_size must be positive")
            if status not in ALLOWED_STATUSES:
                raise ValueError("status is not in the documented reservation status list")
            booking_datetime = _parse_aware_datetime(row["booking_time"].strip())
            if not table_id:
                raise ValueError("table_id is missing")
        except (ValueError, AttributeError) as exc:
            warnings.append(f"Reservation row {row_number} is invalid: {exc}.")
            continue

        local_booking_datetime = booking_datetime.astimezone(cfg.timezone)
        reservation = {
            "reservation_id": reservation_id,
            "guest_phone": row["guest_phone"].strip(),
            "reservation_date": local_booking_datetime.date().isoformat(),
            "reservation_time": local_booking_datetime.strftime("%H:%M"),
            "booking_time": row["booking_time"].strip(),
            "party_size": party_size,
            "table_id": table_id,
            "status": status,
            "section": table_sections.get(table_id),
        }
        reservations.append((local_booking_datetime, reservation))

    reservations.sort(key=lambda item: item[0])
    matching_reservations = [reservation for _, reservation in reservations]
    result: dict[str, Any] = {
        "ok": True,
        "found": bool(matching_reservations),
        "reservations": matching_reservations,
        "message": (
            f"Found {len(matching_reservations)} reservation(s)."
            if matching_reservations
            else "No reservations found for this phone number."
        ),
    }
    if warnings:
        result["warnings"] = warnings
    return result


def _parse_request_datetime(
    reservation_date: str,
    reservation_time: str,
    cfg: ClientConfig | None = None,
) -> tuple[datetime | None, str | None]:
    active_cfg = cfg or get_client_config()
    if not isinstance(reservation_date, str) or not DATE_PATTERN.fullmatch(reservation_date):
        return None, "reservation_date must use YYYY-MM-DD format."
    try:
        parsed_date = date.fromisoformat(reservation_date)
    except ValueError:
        return None, "reservation_date is not a valid calendar date."

    if not isinstance(reservation_time, str) or not TIME_PATTERN.fullmatch(reservation_time):
        return None, "reservation_time must use HH:MM format."
    try:
        parsed_time = time.fromisoformat(reservation_time)
    except ValueError:
        return None, "reservation_time is not a valid time."

    booking_datetime = datetime.combine(parsed_date, parsed_time).replace(
        tzinfo=active_cfg.timezone
    )
    if booking_datetime < datetime.now(active_cfg.timezone):
        return None, "The requested reservation date and time must be in the future."
    hours_ok, hours_err = _validate_within_operating_hours(booking_datetime, active_cfg)
    if not hours_ok:
        return None, hours_err
    return booking_datetime, None


def _confirmed_bookings_by_table(
    rows: list[dict[str, str]], table_ids: set[str]
) -> dict[str, list[datetime]]:
    bookings: dict[str, list[datetime]] = {}
    for row_number, row in enumerate(rows, start=2):
        status = row["status"].strip()
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"reservations.csv has an invalid status at line {row_number}.")
        if status != "confirmed":
            continue

        table_id = row["table_id"].strip()
        if not table_id or table_id not in table_ids:
            raise ValueError(
                f"Confirmed reservation at line {row_number} references an invalid table_id."
            )
        try:
            booking_datetime = _parse_aware_datetime(row["booking_time"].strip())
        except (ValueError, AttributeError) as exc:
            raise ValueError(
                f"Confirmed reservation at line {row_number} has an invalid booking_time."
            ) from exc
        bookings.setdefault(table_id, []).append(booking_datetime)
    return bookings


def compute_slot_end(
    booking_datetime: datetime, cfg: ClientConfig | None = None
) -> datetime:
    """Return the reservation end timestamp before applying the turnaround buffer."""
    active_cfg = cfg or get_client_config()
    return booking_datetime + active_cfg.slot_duration


def find_available_tables(
    party_size: int,
    reservation_date: str,
    reservation_time: str,
    section: str | None = None,
) -> dict[str, Any]:
    """Return active, capacity-matched tables without overlapping confirmed reservations."""
    if type(party_size) is not int or party_size < 1:
        return {
            "ok": False,
            "available": False,
            "tables": [],
            "reason": "party_size must be a positive integer.",
        }

    cfg = get_client_config()
    booking_datetime, date_time_error = _parse_request_datetime(
        reservation_date, reservation_time, cfg
    )
    if date_time_error is not None:
        return {
            "ok": False,
            "available": False,
            "tables": [],
            "reason": date_time_error,
        }

    allowed_sections = cfg.booking_rules.sections
    allowed_sections_text = ", ".join(allowed_sections)
    requested_section: str | None = None
    if section is not None:
        if not isinstance(section, str):
            return {
                "ok": False,
                "available": False,
                "tables": [],
                "reason": f"section must be one of: {allowed_sections_text}.",
            }
        section_values = {value.casefold(): value for value in allowed_sections}
        requested_section = section_values.get(section.strip().casefold())
        if requested_section is None:
            return {
                "ok": False,
                "available": False,
                "tables": [],
                "reason": f"Unsupported section '{section}'. Supported sections for {cfg.restaurant_name}: {allowed_sections_text}.",
            }

    from app.db import is_database_configured, pg_find_available_tables

    assert booking_datetime is not None
    if is_database_configured():
        return pg_find_available_tables(
            party_size, booking_datetime, requested_section
        )

    try:
        table_rows = _read_csv(_active_tables_csv(cfg), {"table_id", "capacity", "section"})
        tables = _parse_tables(table_rows, allowed_sections)
        reservation_rows = _read_csv(
            _active_reservations_csv(cfg), {"booking_time", "table_id", "status"}
        )
        bookings = _confirmed_bookings_by_table(
            reservation_rows, {table["table_id"] for table in tables}
        )
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        return {
            "ok": False,
            "available": False,
            "tables": [],
            "reason": f"Unable to safely check availability: {exc}",
        }

    assert booking_datetime is not None
    slot_end = booking_datetime + cfg.slot_duration
    block_duration = cfg.total_block_duration
    requested_block_end = booking_datetime + block_duration
    available_tables: list[dict[str, Any]] = []
    for table in tables:
        if not table["is_active"] or table["capacity"] < party_size:
            continue
        if requested_section is not None and table["section"] != requested_section:
            continue

        overlaps = any(
            booking_datetime < existing_start + block_duration
            and existing_start < requested_block_end
            for existing_start in bookings.get(table["table_id"], [])
        )
        if not overlaps:
            available_tables.append(
                {
                    "table_id": table["table_id"],
                    "capacity": table["capacity"],
                    "section": table["section"],
                    "availability_status": "available",
                }
            )

    return {
        "ok": True,
        "available": bool(available_tables),
        "tables": available_tables,
        "reason": None if available_tables else "No suitable tables are available for this slot.",
    }
