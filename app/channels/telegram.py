"""Telegram webhook adapter placeholder for future channel integration (Day 12)."""

import os
from typing import Any


def get_telegram_bot_token() -> str:
    """Return configured Telegram bot token from environment variables."""
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def extract_telegram_message(payload: dict[str, Any]) -> tuple[str, str] | None:
    """Extract (sender_id, text) from a Telegram Update payload, if present."""
    if not isinstance(payload, dict):
        return None
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    sender_obj = message.get("from")
    sender_id = (
        str(sender_obj.get("id") or "").strip()
        if isinstance(sender_obj, dict)
        else ""
    )
    text = str(message.get("text") or "").strip()
    if sender_id and text:
        return f"tg_{sender_id}", text
    return None
