"""Web Chat channel adapter bridging FastAPI requests to LangGraph (Day 12)."""

import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.observability import build_traced_config

SENDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_+.:-]{1,100}$")
SAFE_FALLBACK_REPLY = (
    "I received your message, but could not generate a response right now. "
    "Please try again."
)
PENDING_APPROVAL_REPLY = (
    "Your request requires restaurant manager approval before it can be finalized. "
    "It has been held for review and is not yet confirmed."
)


def normalize_sender_id(sender_id: str) -> str:
    """Validate and normalize a channel sender identifier for thread mapping."""
    if not isinstance(sender_id, str):
        raise ValueError("sender_id must be a non-empty string.")
    cleaned = sender_id.strip()
    if not cleaned or not SENDER_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "sender_id must be 1-100 characters using letters, numbers, or _ . : + -."
        )
    return cleaned


def extract_assistant_response(
    out: dict[str, Any] | Any,
) -> tuple[str, str, dict[str, Any] | None]:
    """Safely extract (response_text, status, pending_action) from graph output."""
    if not isinstance(out, dict):
        return SAFE_FALLBACK_REPLY, "success", None

    pending_action = out.get("pending_action")
    has_interrupt = bool(out.get("__interrupt__"))
    is_pending = has_interrupt or pending_action is not None
    if is_pending:
        return PENDING_APPROVAL_REPLY, "pending_approval", pending_action

    messages = out.get("messages")
    if isinstance(messages, list):
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                content = msg.content if isinstance(msg.content, str) else str(msg.content or "")
                if content.strip():
                    return content.strip(), "success", None

    return SAFE_FALLBACK_REPLY, "success", None


async def handle_webchat_message(
    graph: Any,
    *,
    sender_id: str,
    message: str,
) -> dict[str, Any]:
    """Invoke the compiled LangGraph workflow asynchronously for a single sender."""
    normalized_sender = normalize_sender_id(sender_id)
    config, _ = build_traced_config(
        thread_id=normalized_sender,
        tags=["webchat"],
        session_id=normalized_sender,
        metadata={"channel": "webchat"},
    )
    out = await graph.ainvoke(
        {"messages": [HumanMessage(content=message)]},
        config=config,
    )
    response_text, status, pending_action = extract_assistant_response(out)
    return {
        "sender_id": normalized_sender,
        "thread_id": normalized_sender,
        "response": response_text,
        "reply": response_text,
        "status": status,
        "pending_action": pending_action,
    }
