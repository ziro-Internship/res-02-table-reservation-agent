"""Channel adapters for Web Chat, WhatsApp, and Telegram (Day 12)."""

from app.channels.webchat import (
    extract_assistant_response,
    handle_webchat_message,
    normalize_sender_id,
)
from app.channels.whatsapp import extract_whatsapp_messages, verify_whatsapp_webhook

__all__ = [
    "extract_assistant_response",
    "extract_whatsapp_messages",
    "handle_webchat_message",
    "normalize_sender_id",
    "verify_whatsapp_webhook",
]
