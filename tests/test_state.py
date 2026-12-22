"""Tests for AgentState message reducer and conversation history preservation."""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph.message import add_messages

from app.state import AgentState


def test_state_accepts_human_ai_and_tool_messages():
    human = HumanMessage(content="Hi, I want a table for 4.")
    ai = AIMessage(
        content="",
        tool_calls=[{"name": "find_available_tables", "args": {"party_size": 4}, "id": "call_1"}],
    )
    tool = ToolMessage(content='{"available": true}', tool_call_id="call_1")

    state: AgentState = {
        "messages": [human, ai, tool],
        "guest_phone": "+1-555-0101",
        "guest_name": "Aarav",
        "party_size": 4,
        "requires_approval": False,
    }

    assert isinstance(state["messages"][0], HumanMessage)
    assert isinstance(state["messages"][1], AIMessage)
    assert isinstance(state["messages"][2], ToolMessage)
    assert state["guest_phone"] == "+1-555-0101"
    assert state["party_size"] == 4


def test_add_messages_appends_without_overwriting():
    first = [HumanMessage(content="Hello")]
    second = [AIMessage(content="Hi! How can I help?")]
    combined = add_messages(first, second)

    assert len(combined) == 2
    assert combined[0].content == "Hello"
    assert combined[1].content == "Hi! How can I help?"


def test_state_preserves_previous_conversation_history_with_system_message():
    history = [
        SystemMessage(content="Restaurant host prompt"),
        HumanMessage(content="Do you have a table for 2?"),
        AIMessage(content="Yes, what time would you like?"),
    ]
    updated = add_messages(history, [HumanMessage(content="7 PM please.")])

    assert [m.content for m in updated] == [
        "Restaurant host prompt",
        "Do you have a table for 2?",
        "Yes, what time would you like?",
        "7 PM please.",
    ]
