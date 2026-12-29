"""Comprehensive Day 11 tests for HITL approval, input guardrails, and house rules."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from app.guardrails import (
    evaluate_approval_requirement,
    load_operating_hours,
    validate_and_normalize_e164,
    validate_party_size,
    validate_reservation_datetime,
)
from app.graph import build_graph
from app.tools import reservation_tools as read_tools


class ScriptedToolLLM:
    """Deterministic fake LLM for testing Day 11 HITL and validation paths."""

    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, _messages: list[Any]) -> AIMessage:
        if not self._responses:
            return AIMessage(content="Completed.")
        return self._responses.pop(0)


def _future_iso(days: int = 3, hour: int = 19, minute: int = 0) -> str:
    d = datetime.now(read_tools.INDIA_TIMEZONE).date() + timedelta(days=days)
    return f"{d.isoformat()}T{hour:02d}:{minute:02d}:00+05:30"


def _setup_temp_csvs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(read_tools.TABLES_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    res_copy.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)
    return tables_copy, res_copy


# --- 1-5: Approval rule triggers ---


def test_approval_not_required_for_party_of_4_and_10():
    req4, _ = evaluate_approval_requirement(
        "save_reservation", {"action": "create", "party_size": 4, "special_requests": ""}
    )
    req10, _ = evaluate_approval_requirement(
        "save_reservation", {"action": "create", "party_size": 10, "special_requests": ""}
    )
    assert req4 is False
    assert req10 is False


def test_approval_required_for_party_11_private_dining_and_deposit():
    req11, r11 = evaluate_approval_requirement(
        "save_reservation", {"action": "create", "party_size": 11, "special_requests": ""}
    )
    req_priv, r_priv = evaluate_approval_requirement(
        "save_reservation",
        {"action": "create", "party_size": 6, "special_requests": "Private dining room"},
    )
    req_dep, r_dep = evaluate_approval_requirement(
        "save_reservation",
        {"action": "create", "party_size": 6, "special_requests": "Deposit requested"},
    )
    assert req11 is True and "11" in (r11 or "")
    assert req_priv is True and "private" in (r_priv or "").lower()
    assert req_dep is True and "deposit" in (r_dep or "").lower()


# --- 6-10: HITL interrupt, resume, rejection, state preservation, duplicate guard ---


def test_hitl_approved_reservation_executes_once_and_preserves_details(tmp_path, monkeypatch):
    _setup_temp_csvs(tmp_path, monkeypatch)
    booking_iso = _future_iso(days=45, hour=19, minute=0)
    llm = ScriptedToolLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Aarav Patel",
                            "guest_phone": "+1-555-0199",
                            "party_size": 12,
                            "booking_time": booking_iso,
                            "table_id": "T1",
                            "special_requests": "Family gathering",
                        },
                        "id": "call_hitl_ok",
                    }
                ],
            ),
            AIMessage(content="Your booking for 12 guests has been approved and confirmed."),
        ]
    )
    graph = build_graph(llm)
    config = {"configurable": {"thread_id": "hitl-approve-1"}}

    # Pending: tool must NOT execute before approval
    paused = graph.invoke(
        {"messages": [HumanMessage(content="Book for 12 guests")]}, config=config
    )
    assert "__interrupt__" in paused
    assert paused["approval_status"] == "pending"
    assert paused["pending_reservation"]["guest_name"] == "Aarav Patel"
    assert not any(isinstance(m, ToolMessage) for m in paused["messages"])

    # Resume with explicit manager approval
    resumed = graph.invoke(
        Command(resume={"approved": True, "approved_by": "Manager_01", "feedback": "OK"}),
        config=config,
    )
    assert resumed["approval_status"] == "approved"
    assert resumed["manager_feedback"] == "OK"
    tool_msgs = [m for m in resumed["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 1
    assert '"success": true' in tool_msgs[0].content.lower()
    assert "call_hitl_ok" in resumed["executed_tool_call_ids"]

    # Duplicate resume attempt does not re-execute booking
    dup = graph.invoke(None, config=config)
    tool_msgs_after = [m for m in dup["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs_after) == 1


def test_hitl_rejected_reservation_never_executes_tool(tmp_path, monkeypatch):
    _, res_copy = _setup_temp_csvs(tmp_path, monkeypatch)
    before_text = res_copy.read_text(encoding="utf-8")
    booking_iso = _future_iso(days=5, hour=20, minute=0)

    llm = ScriptedToolLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Karan Shah",
                            "guest_phone": "+1-555-0188",
                            "party_size": 12,
                            "booking_time": booking_iso,
                            "table_id": "T1",
                        },
                        "id": "call_hitl_reject",
                    }
                ],
            ),
            AIMessage(content="Sorry, the manager could not approve this request."),
        ]
    )
    graph = build_graph(llm)
    config = {"configurable": {"thread_id": "hitl-reject-1"}}

    paused = graph.invoke({"messages": [HumanMessage(content="Book for 12")]}, config=config)
    assert "__interrupt__" in paused

    resumed = graph.invoke(
        Command(resume={"approved": False, "approved_by": "Manager_01", "feedback": "Full"}),
        config=config,
    )
    assert resumed["approval_status"] == "rejected"
    assert res_copy.read_text(encoding="utf-8") == before_text
    assert "rejected" in resumed["messages"][-1].content.lower() or "could not approve" in resumed["messages"][-1].content.lower()


# --- 11-20: Input validation guardrails ---


@pytest.mark.parametrize("bad_size", [0, -1, -5, "five", "4", 4.5, True, None])
def test_party_size_validation_rejects_invalid_values(bad_size):
    val, err = validate_party_size(bad_size)
    assert val is None
    assert err is not None


def test_party_size_validation_accepts_positive_int():
    val, err = validate_party_size(4)
    assert val == 4
    assert err is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+1-555-0101", "+15550101"),
        ("+91 98765 43210", "+919876543210"),
        ("0044 20 7946 0958", "+442079460958"),
    ],
)
def test_phone_validation_normalizes_valid_e164(raw, expected):
    normalized, err = validate_and_normalize_e164(raw)
    assert normalized == expected
    assert err is None


@pytest.mark.parametrize("bad_phone", ["", "5550101", "not-a-phone", "+123", "+0123456789"])
def test_phone_validation_rejects_invalid_numbers(bad_phone):
    normalized, err = validate_and_normalize_e164(bad_phone)
    assert normalized is None
    assert err is not None


def test_datetime_validation_future_past_outside_hours_and_missing_config(tmp_path):
    valid_dt, err = validate_reservation_datetime(_future_iso(days=2, hour=19, minute=0))
    assert valid_dt is not None and err is None

    past_dt, past_err = validate_reservation_datetime("2020-01-01T19:00:00+05:30")
    assert past_dt is None and "past" in (past_err or "").lower()

    late_dt, late_err = validate_reservation_datetime(_future_iso(days=2, hour=22, minute=0))
    assert late_dt is None and "11:00" in (late_err or "")

    missing_cfg = tmp_path / "missing_client.yaml"
    missing_pol = tmp_path / "missing_policies.md"
    hours, hours_err = load_operating_hours(config_path=missing_cfg, policies_path=missing_pol)
    assert hours is None and "not configured" in (hours_err or "").lower()


# --- 21-24: House rules & pre-tool blocking ---


def test_invalid_reservation_and_invalid_phone_never_reach_tools(tmp_path, monkeypatch):
    _, res_copy = _setup_temp_csvs(tmp_path, monkeypatch)
    before_text = res_copy.read_text(encoding="utf-8")

    llm = ScriptedToolLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Bad Input",
                            "guest_phone": "+1-555-0101",
                            "party_size": "five",
                            "booking_time": _future_iso(days=2, hour=19, minute=0),
                            "table_id": "T1",
                        },
                        "id": "call_bad_size",
                    }
                ],
            ),
            AIMessage(content="Please provide party size as a positive integer."),
        ]
    )
    graph = build_graph(llm)
    out = graph.invoke(
        {"messages": [HumanMessage(content="Book for five")]},
        {"configurable": {"thread_id": "guardrail-bad-size"}},
    )
    assert res_copy.read_text(encoding="utf-8") == before_text
    assert "positive integer" in out["messages"][-2].content.lower()

    # Invalid phone never reaches get_reservation_by_phone
    phone_llm = ScriptedToolLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_reservation_by_phone",
                        "args": {"phone_number": "invalid-phone"},
                        "id": "call_bad_phone",
                    }
                ],
            ),
            AIMessage(content="Please provide a valid E.164 phone number."),
        ]
    )
    phone_graph = build_graph(phone_llm)
    phone_out = phone_graph.invoke(
        {"messages": [HumanMessage(content="Check my booking")]},
        {"configurable": {"thread_id": "guardrail-bad-phone"}},
    )
    assert not phone_out.get("pending_action")
    assert "e.164" in phone_out["messages"][-2].content.lower()
