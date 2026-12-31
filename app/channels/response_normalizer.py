"""Centralized response normalization for guest-facing channels (Telegram & WebChat)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import BaseMessage

_INTERNAL_BLOCK_TYPES = frozenset(
    {
        "thinking",
        "reasoning",
        "redacted_thinking",
        "tool_use",
        "tool_call",
        "function_call",
        "signature",
    }
)


def normalize_response_text(value: Any) -> str:
    """Extract clean, guest-facing text from strings, AIMessages, dicts, or content blocks.

    Ignores internal metadata (e.g., extras, signatures, thinking/tool blocks) and
    never returns raw Python object representations.
    """
    if value is None:
        return ""

    if isinstance(value, BaseMessage):
        return normalize_response_text(value.content)

    if isinstance(value, str):
        return value.strip()

    if isinstance(value, dict):
        block_type = str(value.get("type") or "").strip().lower()
        if block_type in _INTERNAL_BLOCK_TYPES:
            return ""
        if "text" in value:
            text_val = value.get("text")
            if isinstance(text_val, str):
                return text_val.strip()
            if isinstance(text_val, dict) and isinstance(text_val.get("value"), str):
                return text_val["value"].strip()
            return normalize_response_text(text_val)
        return ""

    if isinstance(value, (list, tuple)):
        parts: list[str] = []
        for item in value:
            extracted = normalize_response_text(item)
            if extracted:
                parts.append(extracted)
        return "\n\n".join(parts)

    return ""
