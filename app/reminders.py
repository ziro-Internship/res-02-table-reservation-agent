"""Durable PostgreSQL-backed reservation reminder worker (Render Cron Job)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from dotenv import load_dotenv

from app.channels.telegram import get_telegram_bot_token, send_telegram_message
from app.config import get_client_config
from app.db import get_connection, is_database_configured

logger = logging.getLogger(__name__)


def fetch_due_reminders(lead_hours: int = 3) -> list[dict[str, Any]]:
    """Query confirmed reservations starting within `lead_hours` not yet reminded."""
    if not is_database_configured():
        return []

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT r.reservation_id, r.guest_name, r.guest_phone, r.party_size,
                       r.booking_time, r.table_id, t.section
                FROM reservations r
                LEFT JOIN tables t ON r.table_id = t.table_id
                LEFT JOIN reservation_reminders rr ON rr.reservation_id = r.reservation_id
                WHERE r.status = 'confirmed'
                  AND rr.reservation_id IS NULL
                  AND r.booking_time > NOW()
                  AND r.booking_time <= NOW() + (%s * INTERVAL '1 hour')
                ORDER BY r.booking_time ASC
                """,
                (int(lead_hours),),
            )
            rows = cur.fetchall()

    cfg = get_client_config()
    due: list[dict[str, Any]] = []
    for res_id, guest_name, guest_phone, party_size, booking_dt, table_id, section in rows:
        local_dt = booking_dt.astimezone(cfg.timezone)
        due.append(
            {
                "reservation_id": str(res_id),
                "guest_name": guest_name,
                "guest_phone": guest_phone,
                "party_size": int(party_size),
                "booking_time": local_dt.strftime("%Y-%m-%d at %H:%M"),
                "table_id": table_id,
                "section": section,
                "restaurant_name": cfg.restaurant_name,
            }
        )
    return due


def mark_reminder_sent(reservation_id: str, channel: str) -> None:
    """Persist reminder delivery in PostgreSQL so restarts never duplicate alerts."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO reservation_reminders (reservation_id, channel)
                VALUES (%s, %s)
                ON CONFLICT (reservation_id) DO NOTHING
                """,
                (reservation_id, channel),
            )
        conn.commit()


def format_reminder_message(item: dict[str, Any]) -> str:
    """Build a concise customer-facing reservation reminder."""
    section_text = f" ({item['section']})" if item.get("section") else ""
    return (
        f"Reminder from {item['restaurant_name']}: "
        f"Your table reservation for {item['party_size']} guest(s) "
        f"is scheduled on {item['booking_time']} at table {item['table_id']}{section_text}."
    )


async def run_pending_reminders(
    *,
    lead_hours: int = 3,
    telegram_chat_map: dict[str, str | int] | None = None,
) -> dict[str, int]:
    """Process due reservation reminders without sending duplicates."""
    due = fetch_due_reminders(lead_hours=lead_hours)
    summary = {"checked": len(due), "sent": 0, "skipped": 0}
    token = get_telegram_bot_token()
    chat_map = telegram_chat_map or {}

    for item in due:
        res_id = item["reservation_id"]
        chat_id = chat_map.get(item["guest_phone"]) or chat_map.get(res_id)
        if not token or not chat_id:
            summary["skipped"] += 1
            continue

        msg = format_reminder_message(item)
        delivery = await send_telegram_message(chat_id, msg, bot_token=token)
        if delivery.get("ok"):
            mark_reminder_sent(res_id, "telegram")
            summary["sent"] += 1
            logger.info("reminder_sent", extra={"reservation_id": res_id})
        else:
            summary["skipped"] += 1
            logger.warning("reminder_delivery_failed", extra={"reservation_id": res_id})

    return summary


def main() -> int:
    load_dotenv()
    result = asyncio.run(run_pending_reminders())
    logger.info("reminder_job_completed", extra=result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
