"""Channel adapters for WebChat and Telegram."""

from app.channels.telegram import extract_telegram_message, get_telegram_bot_token
from app.channels.webchat import (
    extract_assistant_response,
    handle_webchat_message,
    normalize_sender_id,
)

__all__ = [
    "extract_assistant_response",
    "extract_telegram_message",
    "get_telegram_bot_token",
    "handle_webchat_message",
    "normalize_sender_id",
]
