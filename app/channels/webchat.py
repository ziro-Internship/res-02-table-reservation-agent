"""Web Chat channel adapter bridging FastAPI requests to LangGraph (Day 12, Phase 16)."""

from datetime import datetime
import json
import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.channels.response_normalizer import normalize_response_text
from app.observability import build_traced_config

SENDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_+.:-]{1,100}$")
SAFE_FALLBACK_REPLY = (
    "I received your message, but could not generate a response right now. "
    "Please try again."
)
SAFE_ERROR_REPLY = (
    "I'm sorry, I couldn't complete your request due to a temporary system issue. "
    "Please try again shortly."
)
PENDING_APPROVAL_REPLY = (
    "Your request requires restaurant manager approval before it can be finalized. "
    "It has been held for review and is not yet confirmed."
)


def normalize_sender_id(sender_id: str) -> str:
    """Validate and normalize a channel sender or thread identifier."""
    if not isinstance(sender_id, str):
        raise ValueError("sender_id must be a non-empty string.")
    cleaned = sender_id.strip()
    if not cleaned or not SENDER_ID_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "Identifier must be 1-100 characters using letters, numbers, or _ . : + -."
        )
    return cleaned


def _current_turn_tool_status(messages: list[Any]) -> str | None:
    """Return 'error' or 'rejected' if the latest turn's ToolMessages failed."""
    last_human_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], HumanMessage):
            last_human_idx = idx
            break

    saw_rejected = False
    saw_confirmed = False
    for msg in messages[last_human_idx + 1 :]:
        if isinstance(msg, ToolMessage):
            try:
                payload = (
                    json.loads(msg.content)
                    if isinstance(msg.content, str)
                    else msg.content
                )
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("status") == "error":
                return "error"
            if payload.get("status") == "rejected":
                saw_rejected = True
            elif payload.get("success") is True:
                saw_confirmed = True

    if saw_rejected and not saw_confirmed:
        return "rejected"
    return None


def format_manager_rejection_reply(feedback: str | None = None) -> str:
    """Return an unambiguous customer-facing message for a manager-rejected booking."""
    base = (
        "The restaurant manager rejected this reservation request, "
        "so your reservation was not confirmed."
    )
    if isinstance(feedback, str) and feedback.strip():
        return f"{base} Reason: {feedback.strip()}"
    return base


def _format_booking_time(raw_time: Any) -> str:
    if not isinstance(raw_time, str) or not raw_time.strip():
        return "the requested date and time"
    text = raw_time.strip()
    try:
        dt = datetime.fromisoformat(text)
        return dt.strftime("%Y-%m-%d at %H:%M")
    except ValueError:
        return text


def _extract_approved_reservation_reply(
    out: dict[str, Any],
    messages: list[Any],
) -> str | None:
    """Build a deterministic confirmation when an approved save_reservation succeeds."""
    if out.get("approval_status") != "approved":
        return None

    last_human_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], HumanMessage):
            last_human_idx = idx
            break

    turn_messages = messages[last_human_idx + 1 :]
    calls_by_id: dict[str, dict[str, Any]] = {}
    for msg in turn_messages:
        if isinstance(msg, AIMessage):
            for call in getattr(msg, "tool_calls", None) or []:
                call_id = call.get("id")
                if isinstance(call_id, str) and call_id:
                    calls_by_id[call_id] = call

    for msg in reversed(turn_messages):
        if not isinstance(msg, ToolMessage):
            continue
        call = calls_by_id.get(getattr(msg, "tool_call_id", "") or "")
        if not call or call.get("name") != "save_reservation":
            continue
        try:
            payload = (
                json.loads(msg.content)
                if isinstance(msg.content, str)
                else msg.content
            )
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("success") is not True:
            continue
        if payload.get("status") not in {"confirmed", "updated"}:
            continue

        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        guest_name = str(args.get("guest_name") or "Guest").strip() or "Guest"
        party_size = args.get("party_size")
        booking_time_str = _format_booking_time(args.get("booking_time"))
        table_id = payload.get("table_id") or args.get("table_id")
        reservation_id = payload.get("reservation_id")

        party_text = f"party of {party_size}" if party_size is not None else "your party"
        reply = (
            f"Your reservation has been approved by the restaurant manager and is now confirmed "
            f"for {guest_name} ({party_text}) on {booking_time_str}"
        )
        if table_id:
            reply += f" at table {table_id}"
        if reservation_id:
            reply += f" (Reservation ID: {reservation_id})"
        return f"{reply}."

    return None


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
    tool_status = (
        _current_turn_tool_status(messages) if isinstance(messages, list) else None
    )
    if tool_status is not None:
        result_status = tool_status
    else:
        result_status = "success"

    if tool_status == "rejected" and out.get("approval_status") == "rejected":
        return (
            format_manager_rejection_reply(out.get("manager_feedback")),
            "rejected",
            None,
        )

    if result_status == "success" and isinstance(messages, list):
        approved_reply = _extract_approved_reservation_reply(out, messages)
        if approved_reply is not None:
            return approved_reply, "success", None

    if isinstance(messages, list):
        for msg in reversed(messages):
            if isinstance(msg, AIMessage):
                content = normalize_response_text(msg)
                if content:
                    return content, result_status, None

    if result_status == "error":
        return SAFE_ERROR_REPLY, "error", None
    return SAFE_FALLBACK_REPLY, result_status, None


async def handle_webchat_message(
    graph: Any,
    *,
    sender_id: str,
    message: str,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """Invoke the compiled LangGraph workflow asynchronously for a single session."""
    normalized_sender = normalize_sender_id(sender_id)
    normalized_thread = (
        normalize_sender_id(thread_id) if thread_id is not None else normalized_sender
    )
    config, _ = build_traced_config(
        thread_id=normalized_thread,
        tags=["webchat"],
        session_id=normalized_thread,
        metadata={"channel": "webchat", "sender_id": normalized_sender},
    )
    out = await graph.ainvoke(
        {"messages": [HumanMessage(content=message)]},
        config=config,
    )
    response_text, status, pending_action = extract_assistant_response(out)
    booking_summary = _extract_booking_summary(out, status, pending_action)
    result: dict[str, Any] = {
        "sender_id": normalized_sender,
        "thread_id": normalized_thread,
        "response": response_text,
        "reply": response_text,
        "status": status,
        "pending_action": pending_action,
    }
    if booking_summary is not None:
        result["booking_summary"] = booking_summary
    return result


def _extract_booking_summary(
    out: dict[str, Any] | Any,
    status: str,
    pending_action: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(out, dict):
        return None
    if pending_action and pending_action.get("name") == "save_reservation":
        args = pending_action.get("args") or {}
        dt_str = str(args.get("booking_time") or "")
        date_part, time_part = _split_date_time(dt_str)
        return {
            "date": date_part,
            "time": time_part,
            "party_size": args.get("party_size"),
            "section": args.get("section"),
            "confirmed": False,
        }

    messages = out.get("messages")
    if not isinstance(messages, list):
        return None
    last_human_idx = -1
    for idx in range(len(messages) - 1, -1, -1):
        if isinstance(messages[idx], HumanMessage):
            last_human_idx = idx
            break
    turn_messages = messages[last_human_idx + 1 :]
    calls_by_id: dict[str, dict[str, Any]] = {}
    for msg in turn_messages:
        if isinstance(msg, AIMessage):
            for call in getattr(msg, "tool_calls", None) or []:
                cid = call.get("id")
                if isinstance(cid, str) and cid:
                    calls_by_id[cid] = call

    for msg in reversed(turn_messages):
        if not isinstance(msg, ToolMessage):
            continue
        call = calls_by_id.get(getattr(msg, "tool_call_id", "") or "")
        if not call or call.get("name") != "save_reservation":
            continue
        try:
            payload = json.loads(msg.content) if isinstance(msg.content, str) else msg.content
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("success") is True and status == "success":
            args = call.get("args") or {}
            date_part, time_part = _split_date_time(str(args.get("booking_time") or ""))
            return {
                "date": date_part,
                "time": time_part,
                "party_size": args.get("party_size"),
                "section": args.get("section"),
                "table_id": payload.get("table_id") or args.get("table_id"),
                "reservation_id": payload.get("reservation_id"),
                "confirmed": payload.get("status") == "confirmed",
            }
    return None


def _split_date_time(raw_iso: str) -> tuple[str | None, str | None]:
    if not raw_iso:
        return None, None
    try:
        dt = datetime.fromisoformat(raw_iso)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M")
    except ValueError:
        return raw_iso, None
