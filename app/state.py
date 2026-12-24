"""The agent's state: everything the graph remembers while it works (Days 9-11)."""
from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    """Shared LangGraph state for the Table Reservation Agent."""

    # Chat history. add_messages appends new messages instead of replacing the list.
    messages: Annotated[list[BaseMessage], add_messages]
    # Optional reservation conversation context fields.
    guest_phone: str | None
    guest_name: str | None
    party_size: int | None
    # Day 11: Human-in-the-Loop (HITL) approval fields for sensitive bookings.
    requires_approval: bool
    approval_status: str | None  # "pending" | "approved" | "rejected"
    approval_reason: str | None
    pending_reservation: dict[str, Any] | None
    manager_feedback: str | None
    manager_id: str | None
    # Tracks executed sensitive tool_call_ids to prevent duplicate execution on resume.
    executed_tool_call_ids: list[str]
    # A risky message action waiting for a human "yes" (Day 11).
    pending_action: dict[str, Any] | None
    # Set to True by a human (or your channel) to let the pending action run.
    approved: bool
