"""WhatsApp Cloud API webhook adapter (Day 12)."""

import hmac
import os
from typing import Any


def verify_whatsapp_webhook(
    mode: str | None,
    token: str | None,
    challenge: str | None,
) -> str | None:
    """Validate Meta WhatsApp webhook verification challenge without leaking secrets."""
    expected_token = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
    if not expected_token or mode != "subscribe" or not token or not challenge:
        return None
    if hmac.compare_digest(token.strip(), expected_token):
        return challenge
    return None


def extract_whatsapp_messages(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract (sender_phone, text) pairs from WhatsApp webhook payloads.

    Ignores status-only events (delivered/read receipts) and non-text payloads.
    """
    extracted: list[tuple[str, str]] = []
    if not isinstance(payload, dict):
        return extracted

    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            # Ignore status-only events when no messages array is present
            messages = value.get("messages")
            if not isinstance(messages, list):
                continue
            for msg in messages:
                if not isinstance(msg, dict) or msg.get("type") != "text":
                    continue
                sender = str(msg.get("from") or "").strip()
                text_obj = msg.get("text")
                body = (
                    str(text_obj.get("body") or "").strip()
                    if isinstance(text_obj, dict)
                    else ""
                )
                if sender and body:
                    extracted.append((sender, body))
    return extracted
