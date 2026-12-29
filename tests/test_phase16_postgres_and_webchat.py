"""Regression tests for Phase 16 PostgreSQL backend, WebChat error handling, and thread IDs."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import app.api as api_module
from app import db as db_module
from app.api import app
from app.channels.webchat import extract_assistant_response
from app.graph import build_graph
from app.tools import reservation_tools as read_tools
from app.tools.save_reservation import save_reservation, trusted_manager_approval


def _future_date(days: int = 45) -> str:
    return (datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=days)).isoformat()


def _future_iso(days: int = 45, hour: int = 19) -> str:
    return f"{_future_date(days)}T{hour:02d}:00:00+05:30"


def _make_mock_conn(fetchone_side_effect=None, fetchall_side_effect=None):
    cur = MagicMock()
    if fetchone_side_effect is not None:
        cur.fetchone.side_effect = fetchone_side_effect
    if fetchall_side_effect is not None:
        cur.fetchall.side_effect = fetchall_side_effect
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.transaction.return_value.__enter__.return_value = None
    conn.cursor.return_value.__enter__.return_value = cur
    return conn, cur


def test_pg_find_available_tables_filters_occupied_slots(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    conn, _ = _make_mock_conn(
        fetchall_side_effect=[
            [("T1", 4, "indoor"), ("T2", 6, "indoor")],
            [("T1",)],  # T1 is occupied
        ]
    )
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn)

    res = read_tools.find_available_tables(4, _future_date(45), "19:00", section="indoor")
    assert res["ok"] is True
    assert res["available"] is True
    assert [t["table_id"] for t in res["tables"]] == ["T2"]


def test_pg_get_reservation_by_phone_returns_matching_rows(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    booking_dt = datetime.fromisoformat(_future_iso(45, 19))
    conn, _ = _make_mock_conn(
        fetchall_side_effect=[
            [
                (
                    "11111111-1111-4111-8111-111111111101",
                    "+15550101",
                    booking_dt,
                    4,
                    "T2",
                    "confirmed",
                    "AC",
                )
            ]
        ]
    )
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn)

    res = read_tools.get_reservation_by_phone("+1-555-0101")
    assert res["ok"] is True
    assert res["found"] is True
    assert res["reservations"][0]["table_id"] == "T2"
    assert res["reservations"][0]["section"] == "AC"


def test_pg_save_reservation_create_update_cancel_and_approval(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    booking_iso = _future_iso(46, 19)
    booking_dt = datetime.fromisoformat(booking_iso)
    res_id = "11111111-1111-4111-8111-111111111199"

    # 1. Create standard reservation
    conn_create, _ = _make_mock_conn(fetchone_side_effect=[(4, True), None])
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn_create)
    created = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Aarav",
            "guest_phone": "+15550101",
            "party_size": 4,
            "booking_time": booking_iso,
            "table_id": "T1",
        }
    )
    assert created["success"] is True and created["status"] == "confirmed"

    # 2. Large group (>10) without approval is rejected
    conn_rej, _ = _make_mock_conn(fetchone_side_effect=[(14, True), None])
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn_rej)
    rejected = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Large Group",
            "guest_phone": "+15550101",
            "party_size": 12,
            "booking_time": booking_iso,
            "table_id": "T1",
        }
    )
    assert rejected["success"] is False and rejected["status"] == "rejected"

    # 3. Large group (>10) WITH trusted_manager_approval succeeds
    conn_app, _ = _make_mock_conn(fetchone_side_effect=[(14, True), None])
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn_app)
    with trusted_manager_approval("Manager_01"):
        approved = save_reservation.invoke(
            {
                "action": "create",
                "guest_name": "Large Group",
                "guest_phone": "+15550101",
                "party_size": 12,
                "booking_time": booking_iso,
                "table_id": "T1",
            }
        )
    assert approved["success"] is True and approved["status"] == "confirmed"

    # 4. Cancel reservation in PostgreSQL
    conn_cancel, _ = _make_mock_conn(
        fetchone_side_effect=[
            (res_id, "Aarav", "+15550101", 4, booking_dt, "T1", "confirmed", "")
        ]
    )
    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: conn_cancel)
    cancelled = save_reservation.invoke(
        {"action": "cancel", "reservation_id": res_id, "guest_phone": "+15550101"}
    )
    assert cancelled["success"] is True and cancelled["status"] == "cancelled"


def test_pg_failure_does_not_silently_fallback_to_csv(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setattr(
        db_module.psycopg,
        "connect",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("db down")),
    )

    res = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Aarav",
            "guest_phone": "+15550101",
            "party_size": 2,
            "booking_time": _future_iso(47, 19),
            "table_id": "T1",
        }
    )
    assert res["success"] is False
    assert res["status"] == "error"


def test_webchat_propagates_tool_error_and_preserves_independent_thread_id(monkeypatch):
    # Tool error in current turn -> status == "error"
    err_out = {
        "messages": [
            HumanMessage(content="Book table"),
            ToolMessage(
                content='{"success": false, "status": "error", "message": "Temporary DB error"}',
                tool_call_id="c1",
            ),
            AIMessage(content="Sorry, I could not save your reservation right now."),
        ]
    }
    reply, status, _ = extract_assistant_response(err_out)
    assert status == "error"
    assert "could not save" in reply.lower()

    # Independent sender_id and thread_id preserved on POST /chat
    seen: list[tuple[str, str]] = []

    class FakeGraph:
        async def ainvoke(self, payload, config):
            seen.append((config["configurable"]["thread_id"], payload["messages"][0].content))
            return {
                "messages": [
                    HumanMessage(content=payload["messages"][0].content),
                    ToolMessage(
                        content='{"success": true, "status": "confirmed"}',
                        tool_call_id="c2",
                    ),
                    AIMessage(content="Confirmed!"),
                ]
            }

    monkeypatch.setattr(api_module, "graph", FakeGraph())
    client = TestClient(app)
    resp = client.post(
        "/chat",
        json={
            "sender_id": "guest_web_42",
            "thread_id": "session_thread_99",
            "message": "Book table",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["sender_id"] == "guest_web_42"
    assert data["thread_id"] == "session_thread_99"
    assert data["status"] == "success"
    assert seen == [("session_thread_99", "Book table")]


def test_hitl_api_chat_and_approve_resumes_original_call_and_prevents_duplicates(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    future_naive = f"{_future_date(45)}T19:00:00"
    inserted_calls: list[tuple] = []

    class RecordingCursor:
        def __init__(self):
            self._fetchone_vals = [(14, True), None]

        def execute(self, sql, params=None):
            if "INSERT INTO reservations" in sql:
                inserted_calls.append(params)

        def fetchone(self):
            return self._fetchone_vals.pop(0) if self._fetchone_vals else None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class RecordingConn:
        def cursor(self):
            return RecordingCursor()

        def transaction(self):
            cm = MagicMock()
            cm.__enter__.return_value = None
            return cm

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: RecordingConn())

    class ReproLLM:
        def __init__(self):
            self.turn = 0

        def bind_tools(self, _t):
            return self

        def invoke(self, msgs):
            self.turn += 1
            last = msgs[-1]
            if isinstance(last, ToolMessage):
                return AIMessage(content=f"Confirmed: {last.content}")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Large Group Test Guest",
                            "guest_phone": "+919000000012",
                            "party_size": 12,
                            "booking_time": future_naive,
                            "table_id": "T21",
                        },
                        "id": f"call_hitl_orig_{self.turn}",
                    }
                ],
            )

    monkeypatch.setattr(api_module, "graph", build_graph(ReproLLM()))
    client = TestClient(app)

    # 1. Initial /chat pauses for manager approval with original call_id and sanitized time
    chat_resp = client.post(
        "/chat",
        json={
            "sender_id": "day16-large-group-guest",
            "thread_id": "day16-large-group-booking-001",
            "message": "Book for 12",
        },
    )
    assert chat_resp.status_code == 200
    chat_data = chat_resp.json()
    assert chat_data["status"] == "pending_approval"
    assert chat_data["pending_action"]["id"] == "call_hitl_orig_1"
    assert chat_data["pending_action"]["args"]["booking_time"].endswith("+05:30")
    assert len(inserted_calls) == 0

    # 2. Wrong thread_id cannot approve another guest's reservation
    wrong_resp = client.post(
        "/approve",
        json={"thread_id": "other-thread-999", "approve": True, "approved_by": "mgr"},
    )
    assert wrong_resp.status_code == 404
    assert len(inserted_calls) == 0

    # 3. Valid /approve resumes original call_id and inserts exactly one confirmed row
    app_resp = client.post(
        "/approve",
        json={
            "thread_id": "day16-large-group-booking-001",
            "approve": True,
            "approved_by": "day16-test-manager",
            "feedback": "Approved for 12 guests",
        },
    )
    assert app_resp.status_code == 200
    app_data = app_resp.json()
    assert app_data["status"] == "success"
    assert app_data["approval_status"] == "approved"
    assert app_data["pending_action"] is None
    assert len(inserted_calls) == 1
    assert "day16-test-manager" in inserted_calls[0]

    # 4. Repeated /approve returns 404 and never creates duplicate reservations
    dup_resp = client.post(
        "/approve",
        json={
            "thread_id": "day16-large-group-booking-001",
            "approve": True,
            "approved_by": "day16-test-manager",
        },
    )
    assert dup_resp.status_code == 404
    assert len(inserted_calls) == 1


def test_hitl_api_rejection_does_not_insert_reservation(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    future_naive = f"{_future_date(46)}T19:00:00"
    inserted_calls: list[tuple] = []

    monkeypatch.setattr(
        db_module.psycopg,
        "connect",
        lambda *_a, **_kw: inserted_calls.append(("connected",)),
    )

    class RejectLLM:
        def bind_tools(self, _t):
            return self

        def invoke(self, msgs):
            last = msgs[-1]
            if isinstance(last, ToolMessage):
                return AIMessage(content="Manager rejected this reservation.")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Rejected Guest",
                            "guest_phone": "+919000000013",
                            "party_size": 12,
                            "booking_time": future_naive,
                            "table_id": "T21",
                        },
                        "id": "call_hitl_reject_1",
                    }
                ],
            )

    monkeypatch.setattr(api_module, "graph", build_graph(RejectLLM()))
    client = TestClient(app)

    chat_resp = client.post(
        "/chat",
        json={"sender_id": "g-rej", "thread_id": "t-rej-1", "message": "Book for 12"},
    )
    assert chat_resp.json()["status"] == "pending_approval"

    rej_resp = client.post(
        "/approve",
        json={
            "thread_id": "t-rej-1",
            "approve": False,
            "approved_by": "day16-test-manager",
            "feedback": "No capacity",
        },
    )
    assert rej_resp.status_code == 200
    rej_data = rej_resp.json()
    assert rej_data["status"] == "rejected"
    assert rej_data["approval_status"] == "rejected"
    assert inserted_calls == []


def test_hitl_api_approval_and_rejection_ignore_stale_pending_llm_text(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    future_date = _future_date(47)
    future_naive = f"{future_date}T19:30:00"
    inserted_calls: list[tuple] = []

    class RecordingCursor:
        def __init__(self):
            self._fetchone_vals = [(14, True), None]

        def execute(self, sql, params=None):
            if "INSERT INTO reservations" in sql:
                inserted_calls.append(params)

        def fetchone(self):
            return self._fetchone_vals.pop(0) if self._fetchone_vals else None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class RecordingConn:
        def cursor(self):
            return RecordingCursor()

        def transaction(self):
            cm = MagicMock()
            cm.__enter__.return_value = None
            return cm

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_a, **_kw: RecordingConn())

    class StalePendingLLM:
        def bind_tools(self, _t):
            return self

        def invoke(self, msgs):
            last = msgs[-1]
            if isinstance(last, ToolMessage):
                return AIMessage(
                    content="Your request is still pending manager approval and is not yet confirmed."
                )
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Aarav Mehta",
                            "guest_phone": "+919000000047",
                            "party_size": 12,
                            "booking_time": future_naive,
                            "table_id": "T21",
                        },
                        "id": "call_stale_1",
                    }
                ],
            )

    monkeypatch.setattr(api_module, "graph", build_graph(StalePendingLLM()))
    client = TestClient(app)

    # Approval path: must override stale pending text with clear confirmation
    chat_ok = client.post(
        "/chat",
        json={"sender_id": "g-stale-ok", "thread_id": "t-stale-ok", "message": "Book for 12"},
    )
    assert chat_ok.json()["status"] == "pending_approval"

    app_resp = client.post(
        "/approve",
        json={
            "thread_id": "t-stale-ok",
            "approve": True,
            "approved_by": "mgr-1",
            "feedback": "Approved",
        },
    )
    assert app_resp.status_code == 200
    app_data = app_resp.json()
    assert app_data["status"] == "success"
    assert app_data["approval_status"] == "approved"
    assert app_data["pending_action"] is None
    assert app_data["reply"] == app_data["response"]
    reply_lower = app_data["reply"].lower()
    assert "approved" in reply_lower and "confirmed" in reply_lower
    assert "aarav mehta" in reply_lower
    assert "12" in reply_lower
    assert future_date in reply_lower and "19:30" in reply_lower
    assert "t21" in reply_lower
    assert "pending" not in reply_lower
    assert "not yet confirmed" not in reply_lower
    assert len(inserted_calls) == 1

    # Rejection path: must override stale pending text with clear rejection
    chat_rej = client.post(
        "/chat",
        json={"sender_id": "g-stale-rej", "thread_id": "t-stale-rej", "message": "Book for 12"},
    )
    assert chat_rej.json()["status"] == "pending_approval"

    rej_resp = client.post(
        "/approve",
        json={
            "thread_id": "t-stale-rej",
            "approve": False,
            "approved_by": "mgr-1",
            "feedback": "Private event booked",
        },
    )
    assert rej_resp.status_code == 200
    rej_data = rej_resp.json()
    assert rej_data["status"] == "rejected"
    assert rej_data["approval_status"] == "rejected"
    assert rej_data["pending_action"] is None
    assert rej_data["reply"] == rej_data["response"]
    rej_lower = rej_data["reply"].lower()
    assert "rejected" in rej_lower
    assert "not confirmed" in rej_lower
    assert "private event booked" in rej_lower
    assert "pending" not in rej_lower
    assert len(inserted_calls) == 1
