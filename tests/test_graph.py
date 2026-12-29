"""Tests for LangGraph workflow wiring, routing, ToolNode, and approval safety."""

import json
from datetime import datetime, timedelta
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END

from app.graph import build_graph, make_call_model, should_continue
from app.llm import OfflineLLM
from app.tools import TOOLS


class ScriptedLLM:
    """Deterministic fake chat model for testing multi-step tool cycles."""

    def __init__(self, responses: list[AIMessage]):
        self._responses = list(responses)
        self.calls: list[list[Any]] = []
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        if not self._responses:
            return AIMessage(content="Done.")
        return self._responses.pop(0)


class FailingLLM:
    """Fake LLM that raises an error during invocation."""

    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        raise RuntimeError("Simulated LLM outage")


def run(graph, thread, text):
    return graph.invoke(
        {"messages": [HumanMessage(content=text)]},
        {"configurable": {"thread_id": thread}},
    )


# --- Existing Day 1-8 backward compatibility tests ---


def test_lookup_runs_end_to_end():
    out = run(build_graph(OfflineLLM()), "t1", "find Hyderabad")
    assert "Here is what I found" in out["messages"][-1].content
    assert not out.get("pending_action")


def test_risky_tool_waits_for_approval():
    graph = build_graph(OfflineLLM())
    out = run(graph, "t2", "send Ravi: your order is ready")
    assert out["pending_action"]["name"] == "send_message"

    config = {"configurable": {"thread_id": "t2"}}
    graph.update_state(config, {"approved": True}, as_node="agent")
    out = graph.invoke(None, config)
    assert not out.get("pending_action")
    assert "(demo) message to Ravi" in out["messages"][-1].content


def test_plain_question_gets_an_answer():
    out = run(build_graph(OfflineLLM()), "t3", "hello")
    assert out["messages"][-1].content


# --- Day 9: Agent node tests ---


def test_call_model_invokes_bound_llm_with_dynamic_system_prompt():
    fake_llm = ScriptedLLM([AIMessage(content="Welcome! How many guests?")])
    call_model = make_call_model(fake_llm)

    result = call_model({"messages": [HumanMessage(content="Hi")]})

    assert len(fake_llm.bound_tools) == len(TOOLS)
    assert isinstance(result["messages"][0], AIMessage)
    assert result["messages"][0].content == "Welcome! How many guests?"
    sent_messages = fake_llm.calls[0]
    assert isinstance(sent_messages[0], SystemMessage)
    assert "find_available_tables" in sent_messages[0].content


def test_call_model_handles_llm_errors_safely():
    call_model = make_call_model(FailingLLM())
    result = call_model({"messages": [HumanMessage(content="Book a table")]})

    reply = result["messages"][0]
    assert isinstance(reply, AIMessage)
    assert "temporary issue" in reply.content.lower()


# --- Day 9: Routing tests ---


def test_should_continue_routes_tool_calls_to_tools():
    ai_with_call = AIMessage(
        content="",
        tool_calls=[{"name": "find_available_tables", "args": {}, "id": "c1"}],
    )
    assert should_continue({"messages": [ai_with_call]}) == "tools"


def test_should_continue_routes_plain_ai_message_to_end():
    assert should_continue({"messages": [AIMessage(content="All set!")]}) == END


def test_should_continue_handles_empty_or_non_ai_state_safely():
    assert should_continue({}) == END
    assert should_continue({"messages": []}) == END
    assert should_continue({"messages": [HumanMessage(content="find Hyderabad")]}) == END


# --- Day 9: ToolNode & complete workflow tests ---


def test_required_reservation_tools_are_registered():
    names = {tool.name for tool in TOOLS}
    assert {
        "find_available_tables",
        "save_reservation",
        "get_reservation_by_phone",
        "search_restaurant_knowledge",
    }.issubset(names)
    assert "send_whatsapp_message" not in names


def test_complete_workflow_single_tool_cycle():
    future_date = (datetime.now().date() + timedelta(days=3)).isoformat()
    fake_llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_available_tables",
                        "args": {
                            "reservation_date": future_date,
                            "reservation_time": "19:00",
                            "party_size": 4,
                        },
                        "id": "call_avail_1",
                    }
                ],
            ),
            AIMessage(content="We have tables available at 19:00 for 4 guests."),
        ]
    )
    graph = build_graph(fake_llm)
    out = run(graph, "cycle-1", f"Do you have a table for 4 on {future_date} at 19:00?")

    tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 1
    payload = json.loads(tool_msgs[0].content)
    assert payload["ok"] is True
    assert "tables" in payload
    assert out["messages"][-1].content == "We have tables available at 19:00 for 4 guests."


def test_complete_workflow_multiple_tool_cycles():
    fake_llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "get_reservation_by_phone",
                        "args": {"guest_phone": "+1-555-0101"},
                        "id": "call_lookup",
                    }
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_available_tables",
                        "args": {
                            "reservation_date": "2026-12-26",
                            "reservation_time": "20:00",
                            "party_size": 2,
                        },
                        "id": "call_avail_2",
                    }
                ],
            ),
            AIMessage(content="I found your booking and checked availability at 20:00."),
        ]
    )
    graph = build_graph(fake_llm)
    out = run(graph, "cycle-2", "Check my booking for +1-555-0101 and availability at 8 PM.")

    tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 2
    assert len(fake_llm.calls) == 3
    assert "checked availability" in out["messages"][-1].content


# --- Day 9: Human approval safety tests ---


def test_large_group_save_reservation_requires_manager_approval(tmp_path, monkeypatch):
    # Point save_reservation to a temporary copy so repository CSVs stay untouched
    from app.tools import reservation_tools as read_tools

    tables_copy = tmp_path / "tables.csv"
    res_copy = tmp_path / "reservations.csv"
    tables_copy.write_text(read_tools.TABLES_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    res_copy.write_text(read_tools.RESERVATIONS_CSV.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(read_tools, "TABLES_CSV", tables_copy)
    monkeypatch.setattr(read_tools, "RESERVATIONS_CSV", res_copy)

    future_iso = (datetime.now().date() + timedelta(days=5)).isoformat() + "T19:00:00+05:30"
    fake_llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "save_reservation",
                        "args": {
                            "action": "create",
                            "guest_name": "Ananya Test",
                            "guest_phone": "+1-555-0199",
                            "party_size": 12,
                            "booking_time": future_iso,
                            "table_id": "T1",
                        },
                        "id": "call_save_large",
                    }
                ],
            ),
            AIMessage(content="Your request for 12 guests is pending manager approval."),
        ]
    )
    graph = build_graph(fake_llm)
    out = run(graph, "safety-large", "Book for 12 people on Dec 27 at 7 PM.")

    # Day 11: sensitive >10-guest booking pauses at human_approval BEFORE tool execution
    tool_msgs = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 0
    assert "__interrupt__" in out
    assert out["requires_approval"] is True
    assert out["approval_status"] == "pending"
    assert out["pending_reservation"]["party_size"] == 12


def test_outbound_message_stops_for_approval_gate():
    fake_llm = ScriptedLLM(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "send_message",
                        "args": {
                            "to": "Asha",
                            "text": "Your table is confirmed!",
                        },
                        "id": "call_msg",
                    }
                ],
            )
        ]
    )
    graph = build_graph(fake_llm)
    out = run(graph, "safety-msg", "Send me a confirmation.")

    assert out["pending_action"]["name"] == "send_message"
    assert not any(isinstance(m, ToolMessage) for m in out["messages"])
