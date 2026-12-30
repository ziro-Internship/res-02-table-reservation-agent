"""Create, update, and cancel reservations in the existing CSV dataset."""

import csv
import logging
import os
import tempfile
import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Generator

from langchain_core.tools import tool
from pydantic import StrictInt

from app.config import get_client_config
from app.tools import reservation_tools as read_tools

RESERVATION_COLUMNS = [
    "reservation_id",
    "guest_name",
    "guest_phone",
    "party_size",
    "booking_time",
    "table_id",
    "status",
    "created_at",
    "updated_at",
    "special_requests",
    "approval_required",
    "approved_by",
    "approved_at",
]

_LOCAL_LOCK = threading.RLock()
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ManagerApproval:
    approved_by: str
    approved_at: str


_MANAGER_APPROVAL: ContextVar[_ManagerApproval | None] = ContextVar(
    "trusted_manager_approval", default=None
)


class _RejectedAction(Exception):
    """An expected validation or business-rule rejection."""


@contextmanager
def trusted_manager_approval(approved_by: str) -> Generator[None, None, None]:
    """Set trusted approval context around a tool call after manager confirmation."""
    manager_id = approved_by.strip() if isinstance(approved_by, str) else ""
    if not manager_id or len(manager_id) > 64:
        raise ValueError("approved_by must contain 1 to 64 characters.")

    approval = _ManagerApproval(
        approved_by=manager_id,
        approved_at=datetime.now(get_client_config().timezone).isoformat(timespec="seconds"),
    )
    token = _MANAGER_APPROVAL.set(approval)
    try:
        yield
    finally:
        _MANAGER_APPROVAL.reset(token)


@contextmanager
def _exclusive_reservation_lock(path: Path) -> Generator[None, None, None]:
    lock_path = path.with_name(f".{path.name}.lock")
    with _LOCAL_LOCK:
        with lock_path.open("a+b") as lock_file:
            if os.name == "nt":
                import msvcrt

                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b"\0")
                    lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _failure(message: str, reservation_id: str | None = None) -> dict[str, Any]:
    return {
        "success": False,
        "status": "rejected",
        "reservation_id": reservation_id,
        "message": message,
    }


def _error(message: str) -> dict[str, Any]:
    return {
        "success": False,
        "status": "error",
        "reservation_id": None,
        "message": message,
    }


def _validate_reservation_id(reservation_id: str | None) -> str:
    if not isinstance(reservation_id, str) or not reservation_id.strip():
        raise _RejectedAction("A reservation_id is required for this action.")
    value = reservation_id.strip()
    try:
        parsed_id = uuid.UUID(value)
    except ValueError as exc:
        raise _RejectedAction("reservation_id must be a valid UUID v4.") from exc
    if parsed_id.version != 4:
        raise _RejectedAction("reservation_id must be a valid UUID v4.")
    return str(parsed_id)


def _validate_name(guest_name: str | None, *, required: bool) -> str | None:
    if guest_name is None and not required:
        return None
    if not isinstance(guest_name, str):
        raise _RejectedAction("guest_name must be provided as text.")
    value = guest_name.strip()
    if not value:
        raise _RejectedAction("guest_name cannot be empty.")
    if len(value) > 120:
        raise _RejectedAction("guest_name cannot exceed 120 characters.")
    return value


def _validate_phone(guest_phone: str | None) -> tuple[str, str]:
    digits = read_tools._normalize_phone_number(guest_phone)
    if digits is None:
        raise _RejectedAction("guest_phone must contain 7 to 15 digits.")
    return digits, f"+{digits}"


def _validate_party_size(party_size: int | None, *, required: bool) -> int | None:
    if party_size is None and not required:
        return None
    if type(party_size) is not int or party_size < 1:
        raise _RejectedAction("party_size must be a positive integer.")
    return party_size


def _validate_table_id(table_id: str | None, *, required: bool) -> str | None:
    if table_id is None and not required:
        return None
    if not isinstance(table_id, str):
        raise _RejectedAction("table_id must be provided as text.")
    value = table_id.strip()
    if not value or len(value) > 16:
        raise _RejectedAction("table_id must contain 1 to 16 characters.")
    return value


def _validate_special_requests(special_requests: str | None) -> str | None:
    if special_requests is None:
        return None
    if not isinstance(special_requests, str):
        raise _RejectedAction("special_requests must be text.")
    return special_requests.strip()


def _requires_approval(party_size: int, special_requests: str) -> bool:
    request_text = special_requests.casefold()
    threshold = get_client_config().booking_rules.large_party_threshold
    return (
        party_size > threshold
        or "private" in request_text
        or "deposit" in request_text
        or "advance payment" in request_text
        or "prepayment" in request_text
    )


def _normalize_booking_time(
    booking_time: str, *, require_future: bool
) -> tuple[datetime, str]:
    if not isinstance(booking_time, str) or not booking_time.strip():
        raise _RejectedAction("booking_time must be an ISO 8601 timestamp with timezone.")
    try:
        parsed = read_tools._parse_aware_datetime(booking_time.strip())
    except ValueError as exc:
        raise _RejectedAction(
            "booking_time must be an ISO 8601 timestamp with timezone."
        ) from exc

    cfg = get_client_config()
    local_time = parsed.astimezone(cfg.timezone)
    if require_future and local_time < datetime.now(cfg.timezone):
        raise _RejectedAction("booking_time must be in the future.")

    hours_ok, hours_err = read_tools._validate_within_operating_hours(local_time, cfg)
    if not hours_ok:
        raise _RejectedAction(hours_err or "Requested time is outside operating hours.")
    return local_time, local_time.isoformat()


def _load_reservation_state(
    reservations_path: Path,
) -> tuple[list[dict[str, str]], dict[str, dict[str, Any]]]:
    cfg = get_client_config()
    tables = read_tools._parse_tables(
        read_tools._read_csv(
            read_tools._active_tables_csv(cfg), {"table_id", "capacity", "section"}
        ),
        cfg.booking_rules.sections,
    )
    table_map = {table["table_id"]: table for table in tables}
    rows = read_tools._read_csv(reservations_path, set(RESERVATION_COLUMNS))
    seen_ids: set[str] = set()

    for row_number, row in enumerate(rows, start=2):
        try:
            reservation_id = uuid.UUID(row["reservation_id"].strip())
            if reservation_id.version != 4:
                raise ValueError("reservation_id must be UUID v4")
        except ValueError as exc:
            raise ValueError(
                f"reservations.csv has an invalid reservation_id at line {row_number}."
            ) from exc
        reservation_id_text = str(reservation_id)
        if reservation_id_text in seen_ids:
            raise ValueError(
                f"reservations.csv has a duplicate reservation_id at line {row_number}."
            )
        seen_ids.add(reservation_id_text)

        if row["status"] not in read_tools.ALLOWED_STATUSES:
            raise ValueError(f"reservations.csv has an invalid status at line {row_number}.")
        if read_tools._normalize_phone_number(row["guest_phone"]) is None:
            raise ValueError(f"reservations.csv has an invalid guest_phone at line {row_number}.")
        if not row["guest_name"].strip() or len(row["guest_name"]) > 120:
            raise ValueError(f"reservations.csv has an invalid guest_name at line {row_number}.")

        try:
            party_size = int(row["party_size"])
            read_tools._parse_aware_datetime(row["booking_time"].strip())
        except ValueError as exc:
            raise ValueError(f"reservations.csv has invalid reservation data at line {row_number}.") from exc
        if party_size < 1:
            raise ValueError(f"reservations.csv has an invalid party_size at line {row_number}.")

        table = table_map.get(row["table_id"].strip())
        if table is None:
            raise ValueError(f"reservations.csv has an invalid table_id at line {row_number}.")
        if party_size > table["capacity"]:
            raise ValueError(
                f"reservations.csv exceeds table capacity at line {row_number}."
            )
        if row["status"] == "confirmed" and not table["is_active"]:
            raise ValueError(
                f"reservations.csv assigns a confirmed booking to an inactive table at line {row_number}."
            )
        if row["approval_required"] not in {"true", "false"}:
            raise ValueError(
                f"reservations.csv has an invalid approval_required value at line {row_number}."
            )
        if _requires_approval(party_size, row["special_requests"]):
            if row["approval_required"] != "true":
                raise ValueError(
                    f"reservations.csv omits approval_required at line {row_number}."
                )
            if row["status"] == "confirmed" and (
                not row["approved_by"].strip() or not row["approved_at"].strip()
            ):
                raise ValueError(
                    f"reservations.csv has an unapproved sensitive booking at line {row_number}."
                )

    confirmed_by_table = read_tools._confirmed_bookings_by_table(
        rows, set(table_map)
    )
    slot_duration = get_client_config().slot_duration
    for starts in confirmed_by_table.values():
        starts.sort()
        for earlier, later in zip(starts, starts[1:]):
            if later < earlier + slot_duration:
                raise ValueError("reservations.csv contains overlapping confirmed bookings.")
    return rows, table_map


def _validate_target_table(
    table_id: str,
    party_size: int,
    table_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    table = table_map.get(table_id)
    if table is None:
        raise _RejectedAction("The requested table does not exist.")
    if not table["is_active"]:
        raise _RejectedAction("The requested table is inactive.")
    if party_size > table["capacity"]:
        raise _RejectedAction("The party size exceeds the selected table's capacity.")
    return table


def _is_overlapping(
    candidate_start: datetime,
    table_id: str,
    rows: list[dict[str, str]],
    table_map: dict[str, dict[str, Any]],
    *,
    excluding_reservation_id: str | None = None,
) -> bool:
    other_rows = [
        row for row in rows if row["reservation_id"] != excluding_reservation_id
    ]
    bookings = read_tools._confirmed_bookings_by_table(other_rows, set(table_map))
    block_duration = get_client_config().total_block_duration
    candidate_end = candidate_start + block_duration
    return any(
        candidate_start < existing_start + block_duration
        and existing_start < candidate_end
        for existing_start in bookings.get(table_id, [])
    )


def _write_reservations_atomically(
    path: Path, rows: list[dict[str, str]]
) -> None:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            newline="",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            writer = csv.DictWriter(file, fieldnames=RESERVATION_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _perform_action(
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
    rows: list[dict[str, str]],
    table_map: dict[str, dict[str, Any]],
    now: str,
) -> tuple[dict[str, Any], bool]:
    approval = _MANAGER_APPROVAL.get()
    if action == "create":
        if reservation_id is not None:
            raise _RejectedAction("reservation_id is generated when creating a reservation.")
        name = _validate_name(guest_name, required=True)
        party = _validate_party_size(party_size, required=True)
        table = _validate_table_id(table_id, required=True)
        requests = _validate_special_requests(special_requests) or ""
        if booking_time is None:
            raise _RejectedAction("booking_time is required when creating a reservation.")
        starts_at, normalized_booking_time = _normalize_booking_time(
            booking_time, require_future=True
        )
        assert name is not None and party is not None and table is not None
        _validate_target_table(table, party, table_map)

        requires_approval = _requires_approval(party, requests)
        if requires_approval and approval is None:
            raise _RejectedAction(
                "Manager approval is required for this sensitive reservation."
            )
        if _is_overlapping(starts_at, table, rows, table_map):
            raise _RejectedAction("The selected table is already booked for an overlapping slot.")

        existing_ids = {row["reservation_id"] for row in rows}
        new_id: str | None = None
        for _ in range(5):
            candidate_id = str(uuid.uuid4())
            if candidate_id not in existing_ids:
                new_id = candidate_id
                break
        if new_id is None:
            raise _RejectedAction("Could not generate a unique reservation ID.")

        row = {
            "reservation_id": new_id,
            "guest_name": name,
            "guest_phone": guest_phone_normalized,
            "party_size": str(party),
            "booking_time": normalized_booking_time,
            "table_id": table,
            "status": "confirmed",
            "created_at": now,
            "updated_at": now,
            "special_requests": requests,
            "approval_required": str(requires_approval).lower(),
            "approved_by": approval.approved_by if requires_approval and approval else "",
            "approved_at": approval.approved_at if requires_approval and approval else "",
        }
        rows.append(row)
        return (
            {
                "success": True,
                "status": "confirmed",
                "reservation_id": new_id,
                "table_id": table,
                "message": "Reservation successfully created.",
            },
            True,
        )

    target_id = _validate_reservation_id(reservation_id)
    current = next((row for row in rows if row["reservation_id"] == target_id), None)
    if current is None:
        raise _RejectedAction("No reservation exists with that reservation_id.")
    current_phone = read_tools._normalize_phone_number(current["guest_phone"])
    if current_phone != guest_phone_digits:
        raise _RejectedAction("The provided phone number does not match this reservation.")

    if action == "cancel":
        if any(
            value is not None
            for value in (guest_name, party_size, booking_time, table_id, special_requests)
        ):
            raise _RejectedAction("cancel does not accept reservation changes.")
        if current["status"] == "cancelled":
            return (
                {
                    "success": True,
                    "status": "cancelled",
                    "reservation_id": target_id,
                    "table_id": current["table_id"],
                    "message": "Reservation was already cancelled.",
                },
                False,
            )
        current["status"] = "cancelled"
        current["updated_at"] = now
        return (
            {
                "success": True,
                "status": "cancelled",
                "reservation_id": target_id,
                "table_id": current["table_id"],
                "message": "Reservation cancelled successfully.",
            },
            True,
        )

    if current["status"] == "cancelled":
        raise _RejectedAction("A cancelled reservation cannot be updated.")
    if current["status"] == "pending_approval" and approval is None:
        raise _RejectedAction(
            "A pending reservation cannot be updated without trusted manager approval."
        )

    name = _validate_name(guest_name, required=False)
    party = _validate_party_size(party_size, required=False)
    table = _validate_table_id(table_id, required=False)
    requests = _validate_special_requests(special_requests)
    if all(value is None for value in (name, party, booking_time, table, requests)):
        raise _RejectedAction("Provide at least one reservation field to update.")
    if booking_time is not None and not isinstance(booking_time, str):
        raise _RejectedAction("booking_time must be an ISO 8601 timestamp with timezone.")

    updated_name = name if name is not None else current["guest_name"]
    updated_party = party if party is not None else int(current["party_size"])
    updated_table = table if table is not None else current["table_id"]
    updated_requests = (
        requests if requests is not None else current["special_requests"]
    )
    time_was_changed = (
        booking_time is not None
        and booking_time.strip() != current["booking_time"].strip()
    )
    starts_at, normalized_booking_time = _normalize_booking_time(
        booking_time if booking_time is not None else current["booking_time"],
        require_future=time_was_changed,
    )
    _validate_target_table(updated_table, updated_party, table_map)
    requires_approval = _requires_approval(updated_party, updated_requests)
    approval_transition = current["status"] == "pending_approval"
    if (requires_approval or approval_transition) and approval is None:
        raise _RejectedAction(
            "Manager approval is required for this sensitive reservation update."
        )
    if _is_overlapping(
        starts_at,
        updated_table,
        rows,
        table_map,
        excluding_reservation_id=target_id,
    ):
        raise _RejectedAction("The selected table is already booked for an overlapping slot.")

    current.update(
        {
            "guest_name": updated_name,
            "party_size": str(updated_party),
            "booking_time": normalized_booking_time,
            "table_id": updated_table,
            "special_requests": updated_requests,
            "updated_at": now,
        }
    )
    if requires_approval or approval_transition:
        current["approval_required"] = "true"
        current["approved_by"] = approval.approved_by if approval else ""
        current["approved_at"] = approval.approved_at if approval else ""
        current["status"] = "confirmed"

    return (
        {
            "success": True,
            "status": current["status"],
            "reservation_id": target_id,
            "table_id": updated_table,
            "message": "Reservation successfully updated.",
        },
        True,
    )


@tool
def save_reservation(
    action: str,
    guest_phone: str | None = None,
    guest_name: str | None = None,
    party_size: StrictInt | None = None,
    booking_time: str | None = None,
    table_id: str | None = None,
    reservation_id: str | None = None,
    special_requests: str | None = None,
) -> dict[str, Any]:
    """Create, update, or cancel a reservation in the CSV-backed reservation store.

    Include special_requests for private-area or deposit requests. Sensitive actions
    require a trusted_manager_approval context established by trusted application
    code; approval is not accepted as a tool argument.
    """
    if action not in {"create", "update", "cancel"}:
        return _failure("action must be create, update, or cancel.", reservation_id)

    try:
        guest_phone_digits, guest_phone_normalized = _validate_phone(guest_phone)
        if action in {"update", "cancel"}:
            _validate_reservation_id(reservation_id)
        elif reservation_id is not None:
            raise _RejectedAction("reservation_id is generated when creating a reservation.")
        if special_requests is not None and not isinstance(special_requests, str):
            raise _RejectedAction("special_requests must be text.")
    except _RejectedAction as exc:
        return _failure(str(exc), reservation_id)

    from app.db import is_database_configured, pg_save_reservation

    cfg = get_client_config()
    now_dt = datetime.now(cfg.timezone)
    if is_database_configured():
        return pg_save_reservation(
            action=action,
            guest_name=guest_name,
            guest_phone_digits=guest_phone_digits,
            guest_phone_normalized=guest_phone_normalized,
            party_size=party_size,
            booking_time=booking_time,
            table_id=table_id,
            reservation_id=reservation_id,
            special_requests=special_requests,
            now_dt=now_dt,
            approval_context=_MANAGER_APPROVAL.get(),
            requires_approval_fn=_requires_approval,
            normalize_booking_time_fn=_normalize_booking_time,
            validate_name_fn=_validate_name,
            validate_party_size_fn=_validate_party_size,
            validate_table_id_fn=_validate_table_id,
        )

    reservations_path = read_tools._active_reservations_csv(cfg)
    now = now_dt.isoformat(timespec="seconds")
    try:
        with _exclusive_reservation_lock(reservations_path):
            rows, table_map = _load_reservation_state(reservations_path)
            result, changed = _perform_action(
                action=action,
                guest_name=guest_name,
                guest_phone_digits=guest_phone_digits,
                guest_phone_normalized=guest_phone_normalized,
                party_size=party_size,
                booking_time=booking_time,
                table_id=table_id,
                reservation_id=reservation_id,
                special_requests=special_requests,
                rows=rows,
                table_map=table_map,
                now=now,
            )
            if changed:
                _write_reservations_atomically(reservations_path, rows)
            return result
    except _RejectedAction as exc:
        return _failure(str(exc), reservation_id)
    except Exception:
        logger.exception("save_reservation_storage_failure", extra={"action": action})
        return _error(
            "I'm sorry, but I couldn't complete your reservation due to a temporary system issue. "
            "Please try again shortly."
        )
