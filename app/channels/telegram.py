"""Telegram Bot API inbound webhook & async outbound channel adapter."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import hmac
import logging
import os
from typing import Any

import httpx

from app.db import get_connection, is_database_configured, is_production_env

logger = logging.getLogger(__name__)

_SEEN_UPDATES: OrderedDict[int, None] = OrderedDict()
_MAX_IN_MEMORY_UPDATES = 5000
TELEGRAM_API_BASE = "https://api.telegram.org"


def get_telegram_bot_token() -> str:
    """Return configured Telegram bot token from environment variables."""
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def get_telegram_webhook_secret() -> str:
    """Return configured Telegram webhook secret token from environment variables."""
    return os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()


def get_telegram_manager_chat_id() -> str:
    """Return optional Telegram chat ID for manager approval notifications."""
    return os.getenv("TELEGRAM_MANAGER_CHAT_ID", "").strip()


def verify_telegram_secret(header_secret: str | None) -> bool:
    """Validate X-Telegram-Bot-Api-Secret-Token against TELEGRAM_WEBHOOK_SECRET."""
    expected = get_telegram_webhook_secret()
    if not expected:
        # Fail closed in production; allow local/unit tests when secret is unset.
        return not is_production_env()
    if not isinstance(header_secret, str) or not header_secret:
        return False
    return hmac.compare_digest(header_secret.strip(), expected)


def extract_telegram_message(payload: dict[str, Any]) -> tuple[str, str] | None:
    """Extract (sender_id, text) from a Telegram Update payload, if present."""
    parsed = extract_telegram_update(payload)
    if parsed is None:
        return None
    _, _, sender_id, text = parsed
    return sender_id, text


def extract_telegram_update(
    payload: dict[str, Any],
) -> tuple[int | None, str, str, str] | None:
    """Extract (update_id, chat_id, sender_id, text) from a Telegram Update payload."""
    if not isinstance(payload, dict):
        return None
    raw_update_id = payload.get("update_id")
    update_id = raw_update_id if type(raw_update_id) is int else None

    message = payload.get("message")
    if not isinstance(message, dict):
        return None

    sender_obj = message.get("from")
    raw_sender = (
        str(sender_obj.get("id") or "").strip()
        if isinstance(sender_obj, dict)
        else ""
    )
    chat_obj = message.get("chat")
    raw_chat = (
        str(chat_obj.get("id") or "").strip()
        if isinstance(chat_obj, dict)
        else raw_sender
    )
    text = str(message.get("text") or "").strip()
    if raw_sender and text:
        return update_id, raw_chat or raw_sender, f"tg_{raw_sender}", text
    return None


def is_duplicate_update(update_id: int | None) -> bool:
    """Return True if this Telegram update_id was already processed."""
    if update_id is None:
        return False

    if is_database_configured():
        try:
            with get_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO telegram_updates (update_id)
                        VALUES (%s)
                        ON CONFLICT (update_id) DO NOTHING
                        """,
                        (update_id,),
                    )
                    inserted = cur.rowcount == 1
                conn.commit()
            return not inserted
        except Exception:
            logger.exception("telegram_update_dedup_db_failed")

    if update_id in _SEEN_UPDATES:
        return True
    _SEEN_UPDATES[update_id] = None
    if len(_SEEN_UPDATES) > _MAX_IN_MEMORY_UPDATES:
        _SEEN_UPDATES.popitem(last=False)
    return False


def clear_in_memory_updates() -> None:
    """Clear the in-memory Telegram update deduplication cache (for tests)."""
    _SEEN_UPDATES.clear()


async def send_telegram_message(
    chat_id: int | str,
    text: str,
    *,
    bot_token: str | None = None,
    timeout: float = 10.0,
    max_retries: int = 2,
) -> dict[str, Any]:
    """Send an outbound Telegram message asynchronously via the Bot API."""
    token = (bot_token if bot_token is not None else get_telegram_bot_token()).strip()
    if not token:
        return {"ok": False, "error": "TELEGRAM_BOT_TOKEN is not configured."}
    if not str(chat_id).strip() or not isinstance(text, str) or not text.strip():
        return {"ok": False, "error": "chat_id and non-empty text are required."}

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    body = {"chat_id": str(chat_id).strip(), "text": text.strip()}

    for attempt in range(max_retries + 1):
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=body)
            if resp.status_code == 429 and attempt < max_retries:
                retry_after = 1.0
                try:
                    retry_after = float(
                        resp.json().get("parameters", {}).get("retry_after", 1.0)
                    )
                except Exception:
                    pass
                await asyncio.sleep(min(retry_after, 5.0))
                continue
            if resp.status_code >= 500 and attempt < max_retries:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            if resp.status_code >= 400:
                logger.warning(
                    "telegram_send_failed",
                    extra={"status_code": resp.status_code},
                )
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "error": f"Telegram API returned HTTP {resp.status_code}.",
                }
            data = resp.json()
            return {"ok": bool(data.get("ok", True)), "result": data.get("result")}
        except httpx.TimeoutException:
            if attempt < max_retries:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            logger.warning("telegram_send_timeout")
            return {"ok": False, "error": "Telegram API request timed out."}
        except httpx.HTTPError:
            logger.warning("telegram_send_http_error")
            return {"ok": False, "error": "Telegram API transport error."}

    return {"ok": False, "error": "Telegram delivery exhausted retries."}


async def notify_manager_telegram(
    *,
    thread_id: str,
    pending_action: dict[str, Any] | None,
    restaurant_name: str,
) -> dict[str, Any] | None:
    """Send a manager approval alert to TELEGRAM_MANAGER_CHAT_ID if configured."""
    manager_chat_id = get_telegram_manager_chat_id()
    if not manager_chat_id:
        return None
    args = (pending_action or {}).get("args") or {}
    guest = args.get("guest_name") or "Guest"
    party = args.get("party_size") or "?"
    booking_time = args.get("booking_time") or "unspecified time"
    message = (
        f"[{restaurant_name}] Manager approval required\n"
        f"Thread: {thread_id}\n"
        f"Guest: {guest} | Party: {party} | Time: {booking_time}"
    )
    return await send_telegram_message(manager_chat_id, message)
