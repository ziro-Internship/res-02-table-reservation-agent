"""Tests for multi-turn conversation memory and thread isolation (Day 10)."""

from typing import Any

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from app.api import app
from app.graph import build_graph


class MemoryAwareMockLLM:
    """Fake LLM that reads full conversation history to verify memory continuity."""

    def __init__(self) -> None:
        self.calls: list[list[Any]] = []
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        human_texts = [m.content for m in messages if isinstance(m, HumanMessage)]
        combined = " ".join(human_texts).lower()

        if len(human_texts) == 1 and "send " in combined:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "send_whatsapp_message",
                        "args": {"to_phone": "+1-555-0101", "message_body": "Pending check"},
                        "id": "call_wa_mem",
                    }
                ],
            )
        if "4" in combined and "tomorrow" in combined and "outdoor" not in combined:
            return AIMessage(content="What time and seating preference would you prefer?")
        if "4" in combined and "tomorrow" in combined and "outdoor" in combined and "7 pm" in combined:
            return AIMessage(
                content="Checking availability for 4 guests tomorrow at 7 PM in the outdoor section."
            )
        return AIMessage(content=f"Saw {len(human_texts)} turn(s): {human_texts[-1]}")


def test_conversation_resumes_and_remembers_booking_details():
    llm = MemoryAwareMockLLM()
    graph = build_graph(llm)
    config = {"configurable": {"thread_id": "guest-conv-1"}}

    first = graph.invoke(
        {"messages": [HumanMessage(content="I'd like a table for 4 tomorrow.")]},
        config=config,
    )
    assert "seating preference" in first["messages"][-1].content.lower()

    second = graph.invoke(
        {"messages": [HumanMessage(content="Outdoor at 7 PM.")]},
        config=config,
    )
    reply = second["messages"][-1].content
    assert "4 guests" in reply
    assert "tomorrow" in reply
    assert "7 PM" in reply
    assert "outdoor" in reply

    # Verify messages were appended once per turn without duplication
    human_msgs = [m for m in second["messages"] if isinstance(m, HumanMessage)]
    assert [m.content for m in human_msgs] == [
        "I'd like a table for 4 tomorrow.",
        "Outdoor at 7 PM.",
    ]


def test_different_thread_ids_maintain_isolated_histories():
    llm = MemoryAwareMockLLM()
    graph = build_graph(llm)

    graph.invoke(
        {"messages": [HumanMessage(content="I'd like a table for 4 tomorrow.")]},
        {"configurable": {"thread_id": "guest-a"}},
    )
    other = graph.invoke(
        {"messages": [HumanMessage(content="Hello, just checking.")]},
        {"configurable": {"thread_id": "guest-b"}},
    )

    human_msgs_b = [m for m in other["messages"] if isinstance(m, HumanMessage)]
    assert len(human_msgs_b) == 1
    assert "4" not in other["messages"][-1].content


def test_approval_state_preserved_across_resumed_thread():
    llm = MemoryAwareMockLLM()
    graph = build_graph(llm)
    config = {"configurable": {"thread_id": "approval-mem-1"}}

    paused = graph.invoke(
        {"messages": [HumanMessage(content="Please send WhatsApp update")]},
        config=config,
    )
    assert paused["pending_action"]["name"] == "send_whatsapp_message"

    state_snapshot = graph.get_state(config)
    assert state_snapshot.values["pending_action"]["name"] == "send_whatsapp_message"


def test_api_generates_and_reuses_conversation_thread_id():
    client = TestClient(app)
    r1 = client.post("/chat", json={"message": "hello"}).json()
    assert r1["thread_id"]

    r2 = client.post(
        "/chat",
        json={"thread_id": r1["thread_id"], "message": "find Hyderabad"},
    ).json()
    assert r2["thread_id"] == r1["thread_id"]
    assert "Here is what I found" in r2["reply"]
