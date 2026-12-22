"""Day 5 Data & Storage Layer audit and regression tests."""

import csv
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.tools import reservation_tools as read_tools
from app.tools.save_reservation import RESERVATION_COLUMNS, _load_reservation_state, save_reservation

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def test_tables_csv_schema_types_and_uniqueness():
    rows = read_tools._read_csv(
        DATA_DIR / "tables.csv", {"table_id", "capacity", "section", "is_active"}
    )
    tables = read_tools._parse_tables(rows)

    assert len(tables) == 50
    table_ids = [t["table_id"] for t in tables]
    assert len(set(table_ids)) == len(table_ids)
    assert all(isinstance(t["capacity"], int) and t["capacity"] >= 1 for t in tables)
    assert all(t["section"] in read_tools.ALLOWED_SECTIONS for t in tables)
    assert all(isinstance(t["is_active"], bool) for t in tables)


def test_reservations_csv_passes_full_loader_validation():
    rows, table_map = _load_reservation_state(DATA_DIR / "reservations.csv")
    assert len(rows) == 200
    assert len(table_map) == 50
    for row in rows:
        assert row["guest_name"].strip()
        assert row["table_id"] in table_map
        assert row["status"] in read_tools.ALLOWED_STATUSES
        assert int(row["party_size"]) <= table_map[row["table_id"]]["capacity"]


def test_customer_messages_csv_references_valid_reservations():
    res_rows = read_tools._read_csv(DATA_DIR / "reservations.csv", set(RESERVATION_COLUMNS))
    res_ids = {r["reservation_id"] for r in res_rows}

    with (DATA_DIR / "customer_messages.csv").open(newline="", encoding="utf-8-sig") as f:
        messages = list(csv.DictReader(f))

    assert len(messages) == 200
    for msg in messages:
        assert msg["message_id"].strip()
        assert read_tools._normalize_phone_number(msg["guest_phone"]) is not None
        if msg["reservation_id"]:
            assert msg["reservation_id"] in res_ids


def test_parse_tables_converts_capacity_to_int_and_rejects_invalid_capacity():
    parsed = read_tools._parse_tables(
        [{"table_id": "T10", "capacity": "12", "section": "family", "is_active": "true"}]
    )
    assert isinstance(parsed[0]["capacity"], int)
    assert parsed[0]["capacity"] >= 4  # numeric comparison: 12 >= 4 (string "12" < "4" would fail)

    with pytest.raises(ValueError, match="invalid capacity"):
        read_tools._parse_tables(
            [{"table_id": "T1", "capacity": "four", "section": "indoor", "is_active": "true"}]
        )
    with pytest.raises(ValueError, match="non-positive capacity"):
        read_tools._parse_tables(
            [{"table_id": "T1", "capacity": "0", "section": "indoor", "is_active": "true"}]
        )


def test_invalid_table_reference_and_status_rejected_by_loader(tmp_path, monkeypatch):
    tables_path = tmp_path / "tables.csv"
    tables_path.write_text("table_id,capacity,section,is_active\nT1,4,indoor,true\n", encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_path)

    bad_table_csv = tmp_path / "bad_table.csv"
    bad_table_csv.write_text(
        ",".join(RESERVATION_COLUMNS)
        + "\n11111111-1111-4111-8111-111111111101,Aarav,+1-555-0101,2,"
        "2026-12-25T19:00:00+05:30,T999,confirmed,2026-12-20T10:00:00+05:30,"
        "2026-12-20T10:00:00+05:30,,false,,\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid table_id"):
        _load_reservation_state(bad_table_csv)

    bad_status_csv = tmp_path / "bad_status.csv"
    bad_status_csv.write_text(
        ",".join(RESERVATION_COLUMNS)
        + "\n11111111-1111-4111-8111-111111111101,Aarav,+1-555-0101,2,"
        "2026-12-25T19:00:00+05:30,T1,waitlisted,2026-12-20T10:00:00+05:30,"
        "2026-12-20T10:00:00+05:30,,false,,\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid status"):
        _load_reservation_state(bad_status_csv)


def test_cancelled_reservation_does_not_block_and_confirmed_overlap_blocks(tmp_path, monkeypatch):
    tables_path = tmp_path / "tables.csv"
    tables_path.write_text("table_id,capacity,section,is_active\nT1,4,indoor,true\n", encoding="utf-8")

    future_date = (datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=5)).isoformat()
    res_path = tmp_path / "reservations.csv"
    res_path.write_text(
        ",".join(RESERVATION_COLUMNS)
        + f"\n11111111-1111-4111-8111-111111111101,Aarav,+1-555-0101,2,"
        f"{future_date}T19:00:00+05:30,T1,cancelled,2026-12-20T10:00:00+05:30,"
        f"2026-12-20T10:00:00+05:30,,false,,\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_path)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_path)

    avail = read_tools.find_available_tables(4, future_date, "19:00")
    assert avail["ok"] is True
    assert avail["available"] is True

    created = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Priya",
            "guest_phone": "+1-555-0102",
            "party_size": 4,
            "booking_time": f"{future_date}T19:00:00+05:30",
            "table_id": "T1",
        }
    )
    assert created["success"] is True

    conflict = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Rohan",
            "guest_phone": "+1-555-0103",
            "party_size": 2,
            "booking_time": f"{future_date}T19:30:00+05:30",
            "table_id": "T1",
        }
    )
    assert conflict["success"] is False
    assert conflict["status"] == "rejected"
