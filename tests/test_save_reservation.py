import csv
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.tools import TOOLS, reservation_tools
from app.tools.save_reservation import save_reservation, trusted_manager_approval

TABLE_FIELDS = ["table_id", "capacity", "section", "is_active"]
RESERVATION_FIELDS = [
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
IST = timezone(timedelta(hours=5, minutes=30))


def _write_rows(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _read_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def _booking_time(days: int = 2, hour: int = 18, minute: int = 0) -> str:
    booking_date = datetime.now(IST).date() + timedelta(days=days)
    return f"{booking_date.isoformat()}T{hour:02d}:{minute:02d}:00+05:30"


def _reservation(
    *,
    reservation_id: str | None = None,
    guest_name: str = "Synthetic Guest",
    guest_phone: str = "+1-555-0101",
    party_size: str = "2",
    booking_time: str | None = None,
    table_id: str = "T1",
    status: str = "confirmed",
    special_requests: str = "",
    approval_required: str = "false",
    approved_by: str = "",
    approved_at: str = "",
) -> dict[str, str]:
    timestamp = booking_time or _booking_time()
    return {
        "reservation_id": reservation_id or str(uuid.uuid4()),
        "guest_name": guest_name,
        "guest_phone": guest_phone,
        "party_size": party_size,
        "booking_time": timestamp,
        "table_id": table_id,
        "status": status,
        "created_at": timestamp,
        "updated_at": timestamp,
        "special_requests": special_requests,
        "approval_required": approval_required,
        "approved_by": approved_by,
        "approved_at": approved_at,
    }


@pytest.fixture
def datasets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    tables_path = tmp_path / "tables.csv"
    reservations_path = tmp_path / "reservations.csv"
    monkeypatch.setattr(reservation_tools, "TABLES_CSV", tables_path)
    monkeypatch.setattr(reservation_tools, "RESERVATIONS_CSV", reservations_path)
    _write_rows(
        tables_path,
        TABLE_FIELDS,
        [
            {"table_id": "T1", "capacity": "4", "section": "indoor", "is_active": "true"},
            {"table_id": "T2", "capacity": "12", "section": "family", "is_active": "true"},
            {"table_id": "T3", "capacity": "6", "section": "AC", "is_active": "false"},
        ],
    )
    _write_rows(reservations_path, RESERVATION_FIELDS, [])
    return {"tables": tables_path, "reservations": reservations_path}


def _invoke(action: str, **kwargs):
    return save_reservation.invoke({"action": action, **kwargs})


def _create_args(**kwargs) -> dict:
    args = {
        "guest_name": "Test Guest",
        "guest_phone": "+1-555-0101",
        "party_size": 2,
        "booking_time": _booking_time(),
        "table_id": "T1",
    }
    args.update(kwargs)
    return args


def test_create_persists_valid_reservation_with_unique_uuid(datasets: dict[str, Path]):
    result = _invoke("create", **_create_args())

    assert result["success"] is True
    assert result["status"] == "confirmed"
    assert uuid.UUID(result["reservation_id"]).version == 4
    saved = _read_rows(datasets["reservations"])
    assert len(saved) == 1
    assert saved[0]["reservation_id"] == result["reservation_id"]
    assert saved[0]["guest_name"] == "Test Guest"
    assert saved[0]["guest_phone"] == "+15550101"
    assert saved[0]["status"] == "confirmed"
    assert saved[0]["table_id"] == "T1"
    assert saved[0]["approval_required"] == "false"


def test_create_generates_distinct_ids_for_multiple_reservations(datasets: dict[str, Path]):
    first = _invoke("create", **_create_args())
    second = _invoke("create", **_create_args(table_id="T2"))

    assert first["reservation_id"] != second["reservation_id"]
    assert len(_read_rows(datasets["reservations"])) == 2


def test_cancel_updates_status_without_deleting_record(datasets: dict[str, Path]):
    existing = _reservation()
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])

    result = _invoke(
        "cancel",
        reservation_id=existing["reservation_id"],
        guest_phone="+1 555 0101",
    )

    saved = _read_rows(datasets["reservations"])
    assert result["success"] is True
    assert result["status"] == "cancelled"
    assert len(saved) == 1
    assert saved[0]["reservation_id"] == existing["reservation_id"]
    assert saved[0]["status"] == "cancelled"
    assert saved[0]["updated_at"] != existing["updated_at"]


def test_cancel_is_idempotent_for_already_cancelled_reservation(datasets: dict[str, Path]):
    existing = _reservation(status="cancelled")
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "cancel",
        reservation_id=existing["reservation_id"],
        guest_phone=existing["guest_phone"],
    )

    assert result["success"] is True
    assert result["status"] == "cancelled"
    assert datasets["reservations"].read_bytes() == before


def test_update_changes_requested_fields_and_preserves_others(datasets: dict[str, Path]):
    existing = _reservation(guest_name="Original Name", special_requests="Window seat")
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    updated_time = _booking_time(days=4, hour=19)

    result = _invoke(
        "update",
        reservation_id=existing["reservation_id"],
        guest_phone=existing["guest_phone"],
        party_size=3,
        booking_time=updated_time,
    )

    saved = _read_rows(datasets["reservations"])[0]
    assert result["success"] is True
    assert result["status"] == "confirmed"
    assert result["reservation_id"] == existing["reservation_id"]
    assert saved["guest_name"] == "Original Name"
    assert saved["special_requests"] == "Window seat"
    assert saved["party_size"] == "3"
    assert saved["booking_time"] == updated_time


def test_update_does_not_conflict_with_its_own_existing_slot(datasets: dict[str, Path]):
    existing = _reservation()
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])

    result = _invoke(
        "update",
        reservation_id=existing["reservation_id"],
        guest_phone=existing["guest_phone"],
        party_size=3,
        booking_time=existing["booking_time"],
    )

    assert result["success"] is True
    assert _read_rows(datasets["reservations"])[0]["party_size"] == "3"


def test_update_rejects_unknown_reservation_id_without_writing(datasets: dict[str, Path]):
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "update",
        reservation_id=str(uuid.uuid4()),
        guest_phone="+1-555-0101",
        party_size=3,
    )

    assert result["success"] is False
    assert "No reservation exists" in result["message"]
    assert datasets["reservations"].read_bytes() == before


def test_update_requires_reservation_id():
    result = _invoke("update", guest_phone="+1-555-0101", party_size=3)

    assert result["success"] is False
    assert "reservation_id is required" in result["message"]


def test_update_rejects_cancelled_reservation(datasets: dict[str, Path]):
    existing = _reservation(status="cancelled")
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])

    result = _invoke(
        "update",
        reservation_id=existing["reservation_id"],
        guest_phone=existing["guest_phone"],
        party_size=3,
    )

    assert result["success"] is False
    assert "cancelled reservation" in result["message"]


def test_invalid_action_is_rejected(datasets: dict[str, Path]):
    before = datasets["reservations"].read_bytes()

    result = _invoke("delete", **_create_args())

    assert result["success"] is False
    assert "action must be create, update, or cancel" in result["message"]
    assert datasets["reservations"].read_bytes() == before


@pytest.mark.parametrize("guest_phone", ["", "not-a-phone", "123", "+1-55-ABCD"])
def test_invalid_phone_is_rejected(datasets: dict[str, Path], guest_phone: str):
    result = _invoke("create", **_create_args(guest_phone=guest_phone))

    assert result["success"] is False
    assert "guest_phone" in result["message"]
    assert _read_rows(datasets["reservations"]) == []


@pytest.mark.parametrize("party_size", [0, -1, None])
def test_invalid_party_size_is_rejected(datasets: dict[str, Path], party_size):
    result = _invoke("create", **_create_args(party_size=party_size))

    assert result["success"] is False
    assert "party_size" in result["message"]
    assert _read_rows(datasets["reservations"]) == []


@pytest.mark.parametrize("party_size", [True, 2.5, "2"])
def test_non_integer_party_size_is_rejected_by_tool_schema(
    datasets: dict[str, Path], party_size
):
    with pytest.raises(ValidationError):
        _invoke("create", **_create_args(party_size=party_size))

    assert _read_rows(datasets["reservations"]) == []


@pytest.mark.parametrize(
    "booking_time",
    [
        "not-a-timestamp",
        "2027-01-01T18:00:00",
        "2000-01-01T18:00:00+05:30",
        "2027-01-01T22:00:00+05:30",
    ],
)
def test_invalid_booking_time_is_rejected(datasets: dict[str, Path], booking_time: str):
    result = _invoke("create", **_create_args(booking_time=booking_time))

    assert result["success"] is False
    assert "booking_time" in result["message"] or "Reservations must" in result["message"]
    assert _read_rows(datasets["reservations"]) == []


def test_nonexistent_table_is_rejected(datasets: dict[str, Path]):
    assert datasets["tables"].exists()
    result = _invoke("create", **_create_args(table_id="MISSING"))

    assert result["success"] is False
    assert "does not exist" in result["message"]


def test_inactive_table_is_rejected(datasets: dict[str, Path]):
    assert datasets["tables"].exists()
    result = _invoke(
        "create",
        **_create_args(table_id="T3", party_size=4),
    )

    assert result["success"] is False
    assert "inactive" in result["message"]


def test_insufficient_table_capacity_is_rejected(datasets: dict[str, Path]):
    assert datasets["tables"].exists()
    result = _invoke("create", **_create_args(party_size=5, table_id="T1"))

    assert result["success"] is False
    assert "capacity" in result["message"]


def test_conflicting_confirmed_reservation_is_rejected(datasets: dict[str, Path]):
    existing = _reservation(booking_time=_booking_time())
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "create",
        **_create_args(booking_time=_booking_time(minute=30)),
    )

    assert result["success"] is False
    assert "already booked" in result["message"]
    assert datasets["reservations"].read_bytes() == before


def test_non_overlapping_reservation_can_use_same_table(datasets: dict[str, Path]):
    existing = _reservation(booking_time=_booking_time())
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])

    result = _invoke(
        "create",
        **_create_args(booking_time=_booking_time(hour=19, minute=30)),
    )

    assert result["success"] is True
    assert len(_read_rows(datasets["reservations"])) == 2


@pytest.mark.parametrize("status", ["cancelled", "pending_approval"])
def test_non_confirmed_reservations_do_not_block_creation(
    datasets: dict[str, Path], status: str
):
    existing = _reservation(booking_time=_booking_time(), status=status)
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])

    result = _invoke(
        "create",
        **_create_args(booking_time=_booking_time(minute=30)),
    )

    assert result["success"] is True


@pytest.mark.parametrize(
    ("party_size", "special_requests", "table_id"),
    [
        (11, "", "T2"),
        (2, "Private dining area requested", "T1"),
        (2, "Deposit requested", "T1"),
    ],
)
def test_sensitive_create_requires_trusted_approval(
    datasets: dict[str, Path],
    party_size: int,
    special_requests: str,
    table_id: str,
):
    result = _invoke(
        "create",
        **_create_args(
            party_size=party_size,
            special_requests=special_requests,
            table_id=table_id,
        ),
    )

    assert result["success"] is False
    assert result["status"] == "rejected"
    assert "Manager approval is required" in result["message"]
    assert _read_rows(datasets["reservations"]) == []


def test_sensitive_create_persists_approval_audit_after_trusted_approval(
    datasets: dict[str, Path],
):
    with trusted_manager_approval("Manager_01"):
        result = _invoke(
            "create",
            **_create_args(
                party_size=11,
                table_id="T2",
                special_requests="Large group",
            ),
        )

    saved = _read_rows(datasets["reservations"])[0]
    assert result["success"] is True
    assert saved["status"] == "confirmed"
    assert saved["approval_required"] == "true"
    assert saved["approved_by"] == "Manager_01"
    assert saved["approved_at"]


def test_manager_approval_is_not_a_tool_argument():
    assert "manager_approved" not in save_reservation.args_schema.model_fields
    assert "trusted_manager_approval" not in save_reservation.args_schema.model_fields


def test_pending_reservation_cannot_be_confirmed_without_trusted_approval(
    datasets: dict[str, Path],
):
    pending = _reservation(
        party_size="12",
        table_id="T2",
        status="pending_approval",
        special_requests="Large group",
        approval_required="true",
    )
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [pending])
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "update",
        reservation_id=pending["reservation_id"],
        guest_phone=pending["guest_phone"],
        party_size=12,
    )

    assert result["success"] is False
    assert "trusted manager approval" in result["message"]
    assert datasets["reservations"].read_bytes() == before


def test_pending_reservation_transitions_only_inside_trusted_approval_context(
    datasets: dict[str, Path],
):
    pending = _reservation(
        party_size="12",
        table_id="T2",
        status="pending_approval",
        special_requests="Large group",
        approval_required="true",
    )
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [pending])

    with trusted_manager_approval("Manager_02"):
        result = _invoke(
            "update",
            reservation_id=pending["reservation_id"],
            guest_phone=pending["guest_phone"],
            party_size=12,
        )

    saved = _read_rows(datasets["reservations"])[0]
    assert result["success"] is True
    assert saved["status"] == "confirmed"
    assert saved["approved_by"] == "Manager_02"


def test_guest_cannot_cancel_another_guests_reservation(datasets: dict[str, Path]):
    existing = _reservation(guest_phone="+1-555-0101")
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "cancel",
        reservation_id=existing["reservation_id"],
        guest_phone="+1-555-0102",
    )

    assert result["success"] is False
    assert "does not match" in result["message"]
    assert datasets["reservations"].read_bytes() == before


def test_update_cannot_modify_an_unrelated_guests_reservation(datasets: dict[str, Path]):
    existing = _reservation(guest_phone="+1-555-0101")

    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    before = datasets["reservations"].read_bytes()

    result = _invoke(
        "update",
        reservation_id=existing["reservation_id"],
        guest_phone="+1-555-0102",
        party_size=3,
    )

    assert result["success"] is False
    assert "does not match" in result["message"]
    assert datasets["reservations"].read_bytes() == before


def test_failed_operation_does_not_corrupt_csv(datasets: dict[str, Path]):
    existing = _reservation()
    _write_rows(datasets["reservations"], RESERVATION_FIELDS, [existing])
    before = datasets["reservations"].read_bytes()

    result = _invoke("create", **_create_args(table_id="MISSING"))

    assert result["success"] is False
    assert datasets["reservations"].read_bytes() == before


def test_concurrent_conflicting_creates_only_commit_one_reservation(
    datasets: dict[str, Path],
):
    def create_for(phone: str):
        return _invoke(
            "create",
            **_create_args(guest_phone=phone),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(
            executor.map(create_for, ["+1-555-0101", "+1-555-0102"])
        )

    assert sum(result["success"] for result in outcomes) == 1
    assert len(_read_rows(datasets["reservations"])) == 1


def test_all_four_day_six_seven_tools_are_registered():
    tool_names = {registered_tool.name for registered_tool in TOOLS}

    assert {
        "get_reservation_by_phone",
        "find_available_tables",
        "save_reservation",
    } <= tool_names
    assert "send_whatsapp_message" not in tool_names
