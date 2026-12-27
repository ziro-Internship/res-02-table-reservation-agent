"""Day 13 edge-case, error-handling, retry, and regression test suite."""

import importlib
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.graph import build_graph
from app.guardrails import (
    load_operating_hours,
    validate_party_size,
    validate_reservation_datetime,
    validate_tool_call,
)
from app.tools import reservation_tools as read_tools
from app.tools.rag_tool import search_restaurant_knowledge
from app.tools.save_reservation import save_reservation
from app.tools.send_whatsapp_message import send_whatsapp_message

save_module = importlib.import_module("app.tools.save_reservation")


class ScriptedEdgeLLM:
    """Deterministic mock LLM for Day 13 edge-case workflow tests."""

    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, _messages: list[Any]) -> AIMessage:
        if not self._responses:
            return AIMessage(content="Done.")
        return self._responses.pop(0)


def _future_date(days: int = 45) -> str:
    return (datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=days)).isoformat()


def _future_iso(days: int = 45, hour: int = 19, minute: int = 0) -> str:
    return f"{_future_date(days)}T{hour:02d}:{minute:02d}:00+05:30"


def _setup_temp_csvs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(read_tools.TABLES_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    res_copy.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)
    return tables_copy, res_copy


# --- 1-11: Input validation & missing information tests ---


@pytest.mark.parametrize("bad_size", [-3, 0, "five", None])
def test_invalid_and_missing_party_sizes_rejected(bad_size: Any):
    val, err = validate_party_size(bad_size)
    assert val is None
    assert "valid number of guests" in (err or "").lower()


def test_past_date_closed_hours_and_missing_operating_hours(tmp_path: Path):
    _, past_err = validate_reservation_datetime("2020-01-01T19:00:00+05:30")
    assert "already passed" in (past_err or "").lower()

    _, closed_err = validate_reservation_datetime(_future_iso(days=5, hour=22, minute=30))
    assert "11:00" in (closed_err or "")

    hours, missing_err = load_operating_hours(
        config_path=tmp_path / "no_client.yaml",
        policies_path=tmp_path / "no_policies.md",
    )
    assert hours is None
    assert "not configured" in (missing_err or "").lower()


def test_missing_date_time_or_incomplete_request_blocks_tool_execution():
    # Missing date and time in tool args
    _, err_missing_date = validate_tool_call(
        "find_available_tables",
        {"party_size": 4, "reservation_date": None, "reservation_time": "19:00"},
    )
    assert err_missing_date is not None

    _, err_missing_time = validate_tool_call(
        "find_available_tables",
        {"party_size": 4, "reservation_date": _future_date(5), "reservation_time": None},
    )
    assert err_missing_time is not None

    # Incomplete request handled by agent asking follow-up without calling any tool
    llm = ScriptedEdgeLLM(
        [
            AIMessage(
                content="I'd be happy to help! How many guests, and what date and time would you prefer?"
            )
        ]
    )
    graph = build_graph(llm)
    out = graph.invoke(
        {"messages": [HumanMessage(content="Book a table for dinner.")]},
        {"configurable": {"thread_id": "incomplete-1"}},
    )
    assert not any(isinstance(m, ToolMessage) for m in out["messages"])
    assert "how many guests" in out["messages"][-1].content.lower()


# --- 12-15: Availability edge cases ---


def test_no_availability_prevents_booking_and_does_not_fabricate_slots(tmp_path, monkeypatch):
    tables_path = tmp_path / "tables.csv"
    tables_path.write_text(
        "table_id,capacity,section,is_active\nT1,2,indoor,true\n",
        encoding="utf-8",
    )
    res_path = tmp_path / "reservations.csv"
    res_path.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_path)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_path)

    llm = ScriptedEdgeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_available_tables",
                        "args": {
                            "party_size": 6,
                            "reservation_date": _future_date(10),
                            "reservation_time": "19:00",
                        },
                        "id": "call_no_avail",
                    }
                ],
            ),
            AIMessage(
                content="Sorry, no tables are available for that time. Would you like to try another time?"
            ),
        ]
    )
    graph = build_graph(llm)
    out = graph.invoke(
        {"messages": [HumanMessage(content="Table for 6?")]},
        {"configurable": {"thread_id": "no-avail-1"}},
    )
    tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 1
    payload = json.loads(tool_msgs[0].content)
    assert payload["available"] is False
    assert payload["tables"] == []
    assert "no tables are available" in out["messages"][-1].content.lower()


# --- 16-21: Database / storage failure tests ---


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("db connection lost"),
        TimeoutError("db lock timeout"),
        OSError("disk query failure"),
        RuntimeError("unexpected transaction error"),
    ],
)
def test_database_failures_return_safe_error_without_false_success(
    tmp_path, monkeypatch, exc: Exception
):
    _setup_temp_csvs(tmp_path, monkeypatch)

    def broken_load(_path):
        raise exc

    monkeypatch.setattr(save_module, "_load_reservation_state", broken_load)
    res = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Aarav",
            "guest_phone": "+15550101",
            "party_size": 2,
            "booking_time": _future_iso(days=45),
            "table_id": "T1",
        }
    )
    assert res["success"] is False
    assert res["status"] == "error"
    assert "temporary system issue" in res["message"].lower()
    assert str(exc) not in res["message"]


def test_duplicate_execution_guard_prevents_double_booking_on_retry(tmp_path, monkeypatch):
    _setup_temp_csvs(tmp_path, monkeypatch)
    booking_iso = _future_iso(days=46, hour=19, minute=0)
    llm = ScriptedEdgeLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Meera",
                            "guest_phone": "+15550177",
                            "party_size": 12,
                            "booking_time": booking_iso,
                            "table_id": "T1",
                        },
                        "id": "call_dup_guard",
                    }
                ],
            ),
            AIMessage(content="Confirmed!"),
        ]
    )
    graph = build_graph(llm)
    config = {"configurable": {"thread_id": "dup-guard-1"}}
    graph.invoke({"messages": [HumanMessage(content="Book for 12")]}, config=config)
    resumed = graph.invoke(
        Command(resume={"approved": True, "approved_by": "Manager_01"}),
        config=config,
    )
    assert len([m for m in resumed["messages"] if isinstance(m, ToolMessage)]) == 1
    dup = graph.invoke(None, config=config)
    assert len([m for m in dup["messages"] if isinstance(m, ToolMessage)]) == 1


# --- 22-28: WhatsApp messaging failure & retry tests ---


def test_whatsapp_transient_failures_retry_bounded_and_recover(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_API_VERSION", "v21.0")
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    req = httpx.Request("POST", "https://graph.facebook.com/v21.0/1234567890/messages")
    post_mock = Mock(
        side_effect=[
            httpx.ConnectError("network blip", request=req),
            httpx.Response(429, text="rate limit"),
            httpx.Response(200, json={"messages": [{"id": "wamid.1"}]}),
        ]
    )
    monkeypatch.setattr(httpx, "post", post_mock)

    result = send_whatsapp_message.invoke(
        {"to_phone": "+15550101", "message_body": "Booking confirmed"}
    )
    assert result["status"] == "sent"
    assert post_mock.call_count == 3


def test_whatsapp_permanent_failures_do_not_retry(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_API_VERSION", "v21.0")

    post_mock = Mock(return_value=httpx.Response(400, text="bad request"))
    monkeypatch.setattr(httpx, "post", post_mock)

    res_bad_api = send_whatsapp_message.invoke(
        {"to_phone": "+15550101", "message_body": "Hi"}
    )
    assert res_bad_api["status"] == "error"
    assert post_mock.call_count == 1

    res_bad_phone = send_whatsapp_message.invoke(
        {"to_phone": "invalid-phone", "message_body": "Hi"}
    )
    assert res_bad_phone["status"] == "error"
    assert post_mock.call_count == 1


def test_whatsapp_timeout_exhausts_bounded_retries(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_API_VERSION", "v21.0")
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    post_mock = Mock(side_effect=httpx.TimeoutException("timeout"))
    monkeypatch.setattr(httpx, "post", post_mock)

    res = send_whatsapp_message.invoke(
        {"to_phone": "+15550101", "message_body": "Reminder"}
    )
    assert res["status"] == "error"
    assert res["message"] == "The WhatsApp request timed out."
    assert post_mock.call_count == 3


def test_saved_reservation_remains_saved_when_whatsapp_fails(tmp_path, monkeypatch):
    _setup_temp_csvs(tmp_path, monkeypatch)
    saved = save_reservation.invoke(
        {
            "action": "create",
            "guest_name": "Neha",
            "guest_phone": "+15550155",
            "party_size": 2,
            "booking_time": _future_iso(days=47),
            "table_id": "T1",
        }
    )
    assert saved["success"] is True
    assert saved["status"] == "confirmed"

    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1234567890")
    monkeypatch.setenv("WHATSAPP_API_VERSION", "v21.0")
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    monkeypatch.setattr(httpx, "post", Mock(side_effect=httpx.TimeoutException("timeout")))

    wa = send_whatsapp_message.invoke(
        {"to_phone": "+15550155", "message_body": "Confirmed"}
    )
    assert wa["status"] == "error"

    lookup = read_tools.get_reservation_by_phone("+15550155")
    assert any(r["reservation_id"] == saved["reservation_id"] and r["status"] == "confirmed" for r in lookup["reservations"])


# --- 29-34: Regression checks (RAG, memory, HITL) ---


def test_day13_regressions_rag_and_memory_intact():
    rag = search_restaurant_knowledge.invoke({"question": "Do you allow pets?"})
    assert rag["ok"] is True and rag["found"] is True

    llm = ScriptedEdgeLLM(
        [
            AIMessage(content="What time would you like?"),
            AIMessage(content="Got it, 4 guests at 7 PM."),
        ]
    )
    graph = build_graph(llm)
    cfg = {"configurable": {"thread_id": "day13-mem"}}
    graph.invoke({"messages": [HumanMessage(content="Table for 4")]}, config=cfg)
    t2 = graph.invoke({"messages": [HumanMessage(content="7 PM")]}, config=cfg)
    assert len([m for m in t2["messages"] if isinstance(m, HumanMessage)]) == 2
