"""Register, inspect, or remove the Telegram HTTPS webhook safely."""

from __future__ import annotations

import argparse
import os
import sys

import httpx
from dotenv import load_dotenv

TELEGRAM_API_BASE = "https://api.telegram.org"


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Manage Telegram Bot webhook.")
    parser.add_argument(
        "--action",
        choices=["set", "info", "delete"],
        default="set",
        help="Webhook action to perform.",
    )
    args = parser.parse_args()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Error: TELEGRAM_BOT_TOKEN is required.", file=sys.stderr)
        return 1

    if args.action == "info":
        resp = httpx.get(f"{TELEGRAM_API_BASE}/bot{token}/getWebhookInfo", timeout=10.0)
        data = resp.json()
        result = data.get("result", {})
        print(
            {
                "ok": data.get("ok"),
                "url": result.get("url"),
                "pending_update_count": result.get("pending_update_count"),
                "last_error_message": result.get("last_error_message"),
            }
        )
        return 0 if data.get("ok") else 1

    if args.action == "delete":
        resp = httpx.post(f"{TELEGRAM_API_BASE}/bot{token}/deleteWebhook", timeout=10.0)
        data = resp.json()
        print({"ok": data.get("ok"), "description": data.get("description")})
        return 0 if data.get("ok") else 1

    base_url = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
    if not base_url.startswith("https://"):
        print(
            "Error: PUBLIC_BASE_URL must start with https:// to register a Telegram webhook.",
            file=sys.stderr,
        )
        return 1
    if not secret:
        print("Error: TELEGRAM_WEBHOOK_SECRET is required.", file=sys.stderr)
        return 1

    webhook_url = f"{base_url}/webhooks/telegram"
    resp = httpx.post(
        f"{TELEGRAM_API_BASE}/bot{token}/setWebhook",
        json={"url": webhook_url, "secret_token": secret},
        timeout=10.0,
    )
    data = resp.json()
    print({"ok": data.get("ok"), "webhook_url": webhook_url, "description": data.get("description")})
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
