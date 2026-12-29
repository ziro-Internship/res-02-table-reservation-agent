"""Integration tests combining multi-turn memory, reservation tools, and RAG (Day 10)."""

import json
from datetime import datetime, timedelta
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.graph import build_graph


class MultiTurnReservationAndRagLLM:
    """Mock LLM driving a realistic multi-turn booking + RAG policy conversation."""

    def __init__(self) -> None:
        self.bound_tools = ()

    def bind_tools(self, tools):
        self.bound_tools = tuple(tools)
        return self

    def invoke(self, messages: list[Any]) -> AIMessage:
        last = messages[-1]
        if isinstance(last, ToolMessage):
            payload = json.loads(last.content)
            if "tables" in payload:
                return AIMessage(
                    content=(
                        f"I checked availability for 4 guests tomorrow at 7 PM in the outdoor section "
                        f"and found {len(payload['tables'])} open table(s)."
                    )
                )
            if "sources" in payload:
                return AIMessage(
                    content=(
                        f"According to {', '.join(payload['sources'])}: "
                        "you can cancel or modify free of charge up to 2 hours before your booking."
                    )
                )
            return AIMessage(content=last.content)

        human_texts = [m.content for m in messages if isinstance(m, HumanMessage)]
        latest = human_texts[-1].lower()
        history = " ".join(human_texts).lower()

        if "cancellation policy" in latest:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "search_restaurant_knowledge",
                        "args": {"question": "What is your cancellation policy?"},
                        "id": "call_rag_cancel",
                    }
                ],
            )
        if "outdoor" in latest and "7 pm" in latest and "4" in history and "tomorrow" in history:
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_available_tables",
                        "args": {
                            "party_size": 4,
                            "reservation_date": (datetime.now().date() + timedelta(days=3)).isoformat(),
                            "reservation_time": "19:00",
                            "section": "outdoor",
                        },
                        "id": "call_avail_mem",
                    }
                ],
            )
        if "table for 4" in latest and "tomorrow" in latest:
            return AIMessage(content="Sure! What time and seating section would you prefer?")

        return AIMessage(content="How can I help with your reservation?")


def test_multi_turn_memory_with_availability_and_rag_policy_lookup():
    graph = build_graph(MultiTurnReservationAndRagLLM())
    config = {"configurable": {"thread_id": "integration-guest-1"}}

    turn1 = graph.invoke(
        {"messages": [HumanMessage(content="Hi, I need a table for 4 tomorrow.")]},
        config=config,
    )
    assert "what time" in turn1["messages"][-1].content.lower()

    turn2 = graph.invoke(
        {"messages": [HumanMessage(content="Outdoor at 7 PM.")]},
        config=config,
    )
    assert "4 guests" in turn2["messages"][-1].content
    assert "outdoor" in turn2["messages"][-1].content.lower()

    turn3 = graph.invoke(
        {"messages": [HumanMessage(content="Also, what is your cancellation policy?")]},
        config=config,
    )
    assert "2 hours" in turn3["messages"][-1].content.lower()
    assert "restaurant_policies.md" in turn3["messages"][-1].content
