"""Day 15 tests for Langfuse observability and reservation safety regressions."""

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.graph import build_graph
from app.guardrails import validate_party_size, validate_reservation_datetime
from app.observability import (
    build_traced_config,
    create_langfuse_handler,
    flush_langfuse,
    is_langfuse_configured,
)
from app.tools import reservation_tools as read_tools
from app.tools.save_reservation import save_reservation


def _future_iso(days: int = 48, hour: int = 19) -> str:
    d = datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=days)
    return f"{d.isoformat()}T{hour:02d}:00:00+05:30"


# --- Stage 2: Langfuse observability tests ---


def test_langfuse_disabled_when_credentials_missing(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)

    assert is_langfuse_configured() is False
    assert create_langfuse_handler() is None

    config, handler = build_traced_config(
        thread_id="eval-TC-01",
        tags=["TC-01", "Happy Path"],
        session_id="eval-session-1",
        metadata={"test_id": "TC-01", "guest_phone": "+15550101", "secret": "do-not-log"},
    )
    assert handler is None
    assert config["configurable"]["thread_id"] == "eval-TC-01"
    assert "callbacks" not in config
    assert config["tags"] == ["TC-01", "Happy Path"]
    assert "guest_phone" not in config["metadata"]
    assert "secret" not in config["metadata"]


def test_langfuse_configured_injects_callback_and_flushes(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-only")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test-only")

    fake_handler = SimpleNamespace(last_trace_id="trace-test-123")
    fake_client = Mock()
    monkeypatch.setitem(
        sys.modules,
        "langfuse.langchain",
        SimpleNamespace(CallbackHandler=lambda: fake_handler),
    )
    monkeypatch.setattr("langfuse.get_client", lambda: fake_client)

    assert is_langfuse_configured() is True
    config, handler = build_traced_config(
        thread_id="eval-TC-06",
        tags=["TC-06", "Guardrails"],
        session_id="eval-session-2",
    )
    assert handler is fake_handler
    assert config["callbacks"] == [fake_handler]
    assert config["configurable"]["thread_id"] == "eval-TC-06"
    assert config["metadata"]["langfuse_tags"] == ["TC-06", "Guardrails"]
    assert config["metadata"]["langfuse_session_id"] == "eval-session-2"

    flush_langfuse()
    fake_client.flush.assert_called_once()


def test_langfuse_handler_init_failure_does_not_break_execution(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test-only")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test-only")

    def broken_handler():
        raise RuntimeError("Langfuse unreachable")

    monkeypatch.setitem(
        sys.modules,
        "langfuse.langchain",
        SimpleNamespace(CallbackHandler=broken_handler),
    )

    config, handler = build_traced_config(thread_id="eval-safe")
    assert handler is None
    assert config["configurable"]["thread_id"] == "eval-safe"
    assert "callbacks" not in config


# --- Stage 3: Regression tests ---


def test_invalid_table_id_and_string_party_size_rejected(tmp_path, monkeypatch):
    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(read_tools.TABLES_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    res_copy.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)

    # String "14" must be rejected as non-integer
    val, err = validate_party_size("14")
    assert val is None and err is not None

    # Non-existent table_id must be rejected by save_reservation
    res = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Aarav",
            "guest_phone": "+15550101",
            "party_size": 2,
            "booking_time": _future_iso(days=49),
            "table_id": "T999",
        }
    )
    assert res["success"] is False
    assert res["status"] == "rejected"


def test_past_date_and_closed_slot_rejected_deterministically():
    _, past_err = validate_reservation_datetime("2020-01-01T19:00:00+05:30")
    assert past_err is not None
    _, closed_err = validate_reservation_datetime(_future_iso(days=5, hour=22))
    assert closed_err is not None


def test_hitl_interrupt_and_rejection_with_traced_config(tmp_path, monkeypatch):
    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(read_tools.TABLES_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    res_copy.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)

    class ScriptedLargeGroupLLM:
        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            if any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage(content="Manager rejected this booking.")
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Group Host",
                            "guest_phone": "+15550188",
                            "party_size": 14,
                            "booking_time": _future_iso(days=50),
                            "table_id": "T1",
                        },
                        "id": "call_day15_hitl",
                    }
                ],
            )

    graph = build_graph(ScriptedLargeGroupLLM())
    config, _ = build_traced_config(thread_id="day15-hitl", tags=["TC-07"])

    paused = graph.invoke({"messages": [HumanMessage(content="Book for 14")]}, config=config)
    assert "__interrupt__" in paused
    assert paused["approval_status"] == "pending"

    resumed = graph.invoke(
        Command(resume={"approved": False, "approved_by": "Manager_01"}),
        config=config,
    )
    assert resumed["approval_status"] == "rejected"


def test_booking_without_seating_preference_succeeds_and_system_prompt_marks_section_optional(
    tmp_path, monkeypatch
):
    from app.prompts import build_system_prompt

    prompt_text = build_system_prompt().format_messages(messages=[])[0].content
    assert "preferred seating section is optional" in prompt_text.lower()

    from app.tools.save_reservation import RESERVATION_COLUMNS

    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(
        "table_id,capacity,section,is_active\nT1,4,indoor,true\nT2,4,AC,true\n",
        encoding="utf-8",
    )
    res_copy.write_text(",".join(RESERVATION_COLUMNS) + "\n", encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)

    f_date = (datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=51)).isoformat()
    f_iso = f"{f_date}T19:00:00+05:30"

    # 1. No seating preference -> finds any table and saves
    avail_any = read_tools.find_available_tables(2, f_date, "19:00")
    assert avail_any["ok"] is True and avail_any["available"] is True
    saved = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Aarav",
            "guest_phone": "+15550101",
            "party_size": 2,
            "booking_time": f_iso,
            "table_id": avail_any["tables"][0]["table_id"],
        }
    )
    assert saved["success"] is True and saved["status"] == "confirmed"

    # 2. Indoor seating requested (non-overlapping 21:00 slot) -> returns indoor table
    avail_indoor = read_tools.find_available_tables(2, f_date, "21:00", section="indoor")
    assert avail_indoor["available"] is True
    assert all(t["section"] == "indoor" for t in avail_indoor["tables"])

    # 3. Unavailable requested section (outdoor) is not silently substituted
    avail_outdoor = read_tools.find_available_tables(2, f_date, "21:00", section="outdoor")
    assert avail_outdoor["available"] is False
    assert avail_outdoor["tables"] == []
