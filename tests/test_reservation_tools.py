import csv
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.tools import reservation_tools
from app.tools.reservation_tools import find_available_tables, get_reservation_by_phone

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


def _table(
    table_id: str = "T1",
    capacity: str = "4",
    section: str = "indoor",
    is_active: str = "true",
) -> dict[str, str]:
    return {
        "table_id": table_id,
        "capacity": capacity,
        "section": section,
        "is_active": is_active,
    }


def _reservation(
    *,
    phone: str = "+1-555-0101",
    booking_time: str = "2027-01-01T18:00:00+05:30",
    table_id: str = "T1",
    status: str = "confirmed",
    party_size: str = "2",
    reservation_id: str | None = None,
) -> dict[str, str]:
    timestamp = booking_time
    return {
        "reservation_id": reservation_id or str(uuid.uuid4()),
        "guest_name": "Synthetic Guest",
        "guest_phone": phone,
        "party_size": party_size,
        "booking_time": booking_time,
        "table_id": table_id,
        "status": status,
        "created_at": timestamp,
        "updated_at": timestamp,
        "special_requests": "",
        "approval_required": "false",
        "approved_by": "",
        "approved_at": "",
    }


@pytest.fixture
def csv_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    tables_path = tmp_path / "tables.csv"
    reservations_path = tmp_path / "reservations.csv"
    monkeypatch.setattr(reservation_tools, "TABLES_CSV", tables_path)
    monkeypatch.setattr(reservation_tools, "RESERVATIONS_CSV", reservations_path)
    _write_rows(
        tables_path,
        TABLE_FIELDS,
        [
            _table("T1", "4", "indoor"),
            _table("T2", "2", "outdoor"),
            _table("T3", "8", "family"),
            _table("T4", "6", "AC", "false"),
        ],
    )
    _write_rows(reservations_path, RESERVATION_FIELDS, [])
    return {"tables": tables_path, "reservations": reservations_path}


def _future_date(days: int = 2) -> str:
    return (datetime.now(IST).date() + timedelta(days=days)).isoformat()


def _check(csv_files: dict[str, Path], **kwargs):
    assert reservation_tools.TABLES_CSV == csv_files["tables"]
    return find_available_tables(
        party_size=kwargs.get("party_size", 2),
        reservation_date=kwargs.get("reservation_date", _future_date()),
        reservation_time=kwargs.get("reservation_time", "18:00"),
        section=kwargs.get("section"),
    )


def test_phone_lookup_returns_reservation_details(csv_files: dict[str, Path]):
    row = _reservation(phone="+1-555-0101", table_id="T1")
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [row])

    result = get_reservation_by_phone("+1 555 0101")

    assert result["ok"] is True
    assert result["found"] is True
    assert result["reservations"] == [
        {
            "reservation_id": row["reservation_id"],
            "guest_phone": "+1-555-0101",
            "reservation_date": "2027-01-01",
            "reservation_time": "18:00",
            "booking_time": "2027-01-01T18:00:00+05:30",
            "party_size": 2,
            "table_id": "T1",
            "status": "confirmed",
            "section": "indoor",
        }
    ]


def test_phone_lookup_returns_empty_result_for_unknown_number(csv_files: dict[str, Path]):
    assert csv_files["reservations"].exists()
    result = get_reservation_by_phone("+1-555-0199")

    assert result["ok"] is True
    assert result["found"] is False
    assert result["reservations"] == []
    assert "No reservations found" in result["message"]


def test_phone_lookup_includes_multiple_historical_and_cancelled_bookings(
    csv_files: dict[str, Path],
):
    rows = [
        _reservation(
            phone="+1-555-0101",
            booking_time="2026-12-01T12:00:00+05:30",
            status="cancelled",
        ),
        _reservation(
            phone="1 555 0101",
            booking_time="2026-12-02T13:00:00+05:30",
            status="pending_approval",
        ),
        _reservation(
            phone="+1 (555) 0101",
            booking_time="2026-12-03T14:00:00+05:30",
            status="confirmed",
        ),
    ]
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, rows)

    result = get_reservation_by_phone("+1-555-0101")

    assert [row["status"] for row in result["reservations"]] == [
        "cancelled",
        "pending_approval",
        "confirmed",
    ]
    assert len(result["reservations"]) == 3


@pytest.mark.parametrize(
    "phone_number",
    ["", "not a phone", "123", "+1-55-ABCD", None],
)
def test_phone_lookup_rejects_invalid_phone_numbers(
    phone_number: str | None,
):
    result = get_reservation_by_phone(phone_number)

    assert result["ok"] is False
    assert result["found"] is False
    assert result["reservations"] == []
    assert "valid phone number" in result["error"]


def test_phone_lookup_reports_missing_reservation_dataset(
    csv_files: dict[str, Path],
):
    csv_files["reservations"].unlink()

    result = get_reservation_by_phone("+1-555-0101")

    assert result["ok"] is False
    assert "Unable to read the reservation dataset" in result["error"]


def test_phone_lookup_skips_malformed_matching_record_with_warning(
    csv_files: dict[str, Path],
):
    row = _reservation(phone="+1-555-0101", party_size="not-a-number")
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [row])

    result = get_reservation_by_phone("+1-555-0101")

    assert result["ok"] is True
    assert result["found"] is False
    assert result["reservations"] == []
    assert "warnings" in result


def test_phone_lookup_does_not_change_source_csvs(csv_files: dict[str, Path]):
    row = _reservation(phone="+1-555-0101")
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [row])
    before = {
        key: path.read_bytes()
        for key, path in csv_files.items()
    }

    get_reservation_by_phone("+1-555-0101")

    assert {key: path.read_bytes() for key, path in csv_files.items()} == before


def test_available_tables_include_only_suitable_active_tables(csv_files: dict[str, Path]):
    result = _check(csv_files, party_size=4)

    assert result["ok"] is True
    assert result["available"] is True
    assert result["tables"] == [
        {
            "table_id": "T1",
            "capacity": 4,
            "section": "indoor",
            "availability_status": "available",
        },
        {
            "table_id": "T3",
            "capacity": 8,
            "section": "family",
            "availability_status": "available",
        },
    ]


def test_available_tables_exclude_insufficient_capacity_and_inactive_tables(
    csv_files: dict[str, Path],
):
    result = _check(csv_files, party_size=7)

    assert [table["table_id"] for table in result["tables"]] == ["T3"]
    assert "T2" not in [table["table_id"] for table in result["tables"]]
    assert "T4" not in [table["table_id"] for table in result["tables"]]


def test_available_tables_respect_requested_section(csv_files: dict[str, Path]):
    result = _check(csv_files, party_size=2, section="AC")

    assert result["ok"] is True
    assert result["tables"] == []
    assert result["available"] is False


def test_confirmed_reservation_blocks_overlapping_table(csv_files: dict[str, Path]):
    existing = _reservation(
        table_id="T1",
        booking_time=f"{_future_date()}T18:00:00+05:30",
    )
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [existing])

    result = _check(csv_files, reservation_time="18:30")

    assert "T1" not in [table["table_id"] for table in result["tables"]]


def test_exactly_ninety_minute_gap_does_not_block_table(csv_files: dict[str, Path]):
    existing = _reservation(
        table_id="T1",
        booking_time=f"{_future_date()}T18:00:00+05:30",
    )
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [existing])

    result = _check(csv_files, reservation_time="19:30")

    assert "T1" in [table["table_id"] for table in result["tables"]]


def test_reservation_starting_one_minute_before_slot_end_blocks_table(
    csv_files: dict[str, Path],
):
    existing = _reservation(
        table_id="T1",
        booking_time=f"{_future_date()}T18:00:00+05:30",
    )
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [existing])

    result = _check(csv_files, reservation_time="19:29")

    assert "T1" not in [table["table_id"] for table in result["tables"]]


@pytest.mark.parametrize("status", ["cancelled", "pending_approval"])
def test_non_confirmed_reservations_do_not_block_table(
    csv_files: dict[str, Path], status: str
):
    existing = _reservation(
        table_id="T1",
        booking_time=f"{_future_date()}T18:00:00+05:30",
        status=status,
    )
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [existing])

    result = _check(csv_files, reservation_time="18:30")

    assert "T1" in [table["table_id"] for table in result["tables"]]


@pytest.mark.parametrize("reservation_time", ["10:59", "21:31", "22:00"])
def test_availability_rejects_times_outside_operating_hours(
    csv_files: dict[str, Path], reservation_time: str
):
    result = _check(csv_files, reservation_time=reservation_time)

    assert result["ok"] is False
    assert result["available"] is False
    assert "11:00" in result["reason"]
    assert result["tables"] == []


def test_availability_accepts_last_full_slot_at_2130(csv_files: dict[str, Path]):
    result = _check(csv_files, reservation_time="21:30")

    assert result["ok"] is True
    assert result["available"] is True


@pytest.mark.parametrize("party_size", [0, -1, True, 2.5, "2", None])
def test_availability_rejects_invalid_party_size(csv_files: dict[str, Path], party_size):
    result = _check(csv_files, party_size=party_size)

    assert result["ok"] is False
    assert result["available"] is False
    assert "positive integer" in result["reason"]


@pytest.mark.parametrize(
    ("reservation_date", "reservation_time"),
    [
        ("2027/01/01", "18:00"),
        ("2027-02-30", "18:00"),
        (_future_date(), "6:00 PM"),
        (_future_date(), "24:00"),
        (_future_date(), "18:00:00"),
    ],
)
def test_availability_rejects_malformed_date_or_time(
    csv_files: dict[str, Path], reservation_date: str, reservation_time: str
):
    result = _check(
        csv_files,
        reservation_date=reservation_date,
        reservation_time=reservation_time,
    )

    assert result["ok"] is False
    assert result["available"] is False
    assert result["tables"] == []


def test_availability_rejects_past_date(csv_files: dict[str, Path]):
    result = _check(csv_files, reservation_date="2000-01-01")

    assert result["ok"] is False
    assert "future" in result["reason"]


def test_availability_rejects_unknown_section(csv_files: dict[str, Path]):
    result = _check(csv_files, section="rooftop")

    assert result["ok"] is False
    assert "section" in result["reason"]


def test_no_suitable_tables_returns_clean_result(csv_files: dict[str, Path]):
    result = _check(csv_files, party_size=20)

    assert result == {
        "ok": True,
        "available": False,
        "tables": [],
        "reason": "No suitable tables are available for this slot.",
    }


@pytest.mark.parametrize("missing_file", ["tables", "reservations"])
def test_availability_reports_missing_dataset(
    csv_files: dict[str, Path], missing_file: str
):
    csv_files[missing_file].unlink()

    result = _check(csv_files)

    assert result["ok"] is False
    assert result["available"] is False
    assert result["tables"] == []
    assert "Unable to safely check availability" in result["reason"]


@pytest.mark.parametrize(
    "bad_reservation",
    [
        _reservation(booking_time="not-a-timestamp"),
        _reservation(table_id="MISSING"),
        _reservation(status="unknown"),
    ],
)
def test_availability_fails_closed_for_malformed_reservations(
    csv_files: dict[str, Path], bad_reservation: dict[str, str]
):
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [bad_reservation])

    result = _check(csv_files)

    assert result["ok"] is False
    assert result["available"] is False
    assert result["tables"] == []
    assert "Unable to safely check availability" in result["reason"]


def test_availability_handles_utc_reservations_using_actual_instants(
    csv_files: dict[str, Path],
):
    local_date = _future_date()
    existing = _reservation(
        table_id="T1",
        booking_time=f"{local_date}T08:30:00+00:00",
    )
    _write_rows(csv_files["reservations"], RESERVATION_FIELDS, [existing])

    result = _check(
        csv_files,
        reservation_date=local_date,
        reservation_time="14:30",
    )

    assert "T1" not in [table["table_id"] for table in result["tables"]]


def test_both_tools_leave_source_csvs_unchanged(csv_files: dict[str, Path]):
    _write_rows(
        csv_files["reservations"],
        RESERVATION_FIELDS,
        [_reservation(phone="+1-555-0101")],
    )
    before = {key: path.read_bytes() for key, path in csv_files.items()}

    get_reservation_by_phone("+1-555-0101")
    _check(csv_files)

    assert {key: path.read_bytes() for key, path in csv_files.items()} == before
