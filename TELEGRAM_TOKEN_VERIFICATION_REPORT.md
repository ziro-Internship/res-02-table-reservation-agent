# `TELEGRAM_BOT_TOKEN` & Telegram Webhook Verification Report

> **Security Notice:** No bot token or webhook secret values, lengths, or partial fragments were printed, logged, or included in this report.

## 1. Per-Environment & Per-Service Status
| Target | Check | Status | Details |
|---|---|---|---|
| **Local (`.env`)** | `.env` file & `TELEGRAM_BOT_TOKEN` presence | **PASS** | `.env` exists and `TELEGRAM_BOT_TOKEN` is non-empty (`dotenv_exists: True`, `env_configured: True`). |
| **Local (`app`)** | Runtime loading (`get_telegram_bot_token()`) | **PASS** | `app_loaded: True`; `tests/test_telegram_production.py` passed (`2 passed in 1.87s`). |
| **Webhook Endpoint (`app/api.py`)** | Route, header auth & URL builder | **PASS** | `POST /webhooks/telegram` validates `X-Telegram-Bot-Api-Secret-Token` via `verify_telegram_secret()`. `scripts/register_telegram_webhook.py` builds `https://<PUBLIC_BASE_URL>/webhooks/telegram`, requires `https://`, and sends `secret_token` without logging credentials. |
| **Local `PUBLIC_BASE_URL` & Secret** | Pre-registration config check | **FAIL** (local `.env` incomplete) | Local `.env` has `PUBLIC_BASE_URL=""` (`is_https: False`) and `TELEGRAM_WEBHOOK_SECRET` unset (`secret_set: False`), so production webhook registration cannot run from local `.env` without the Render URL and secret. |
| **Telegram Bot API (`getWebhookInfo`)** | Current webhook registration | **FAIL** (webhook unset) | `scripts/register_telegram_webhook.py --action info` returned `{'ok': True, 'url': '', 'pending_update_count': 0, 'last_error_message': None}`. |
| **Webhook Registration (`--action set`)** | Production webhook execution | **NOT VERIFIED** (blocked) | Authenticated Render Shell access is unavailable on this host, and `PUBLIC_BASE_URL` / `TELEGRAM_WEBHOOK_SECRET` are not configured locally. Registration was not executed to avoid inventing a URL or using localhost. |
| **`res-02-web` (Render)** | Blueprint declaration (`render.yaml`) | **PASS** | Declares `PUBLIC_BASE_URL`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_WEBHOOK_SECRET` (`sync: false`). |
| **`res-02-web` (Render)** | Env var presence, runtime loading & logs | **NOT VERIFIED** | Authenticated Render MCP / Render CLI access is unavailable on this host. |
| **`res-02-reminders` (Render)** | Blueprint declaration (`render.yaml`) | **PASS** | Declares `TELEGRAM_BOT_TOKEN` (`sync: false`); `TELEGRAM_WEBHOOK_SECRET` is not needed for outbound cron reminders. |
| **`res-02-reminders` (Render)** | Env var presence, runtime loading & logs | **NOT VERIFIED** | Authenticated Render MCP / Render CLI access is unavailable on this host. |
| **End-to-End Telegram Delivery** | Live inbound + outbound round-trip | **NOT VERIFIED** | Cannot be verified until the production HTTPS webhook is registered and a live message is tested. |
| **Git & Security** | Secret exposure & `.gitignore` | **PASS** | `.gitignore:3:*.env` excludes `.env`; tracked-file scan returned `0` token hits; no secrets logged. |

## 2. Why the Webhook URL Is Currently Empty
1. `register_telegram_webhook.py` is intentionally not auto-run at application startup (to avoid race conditions/duplicate registrations).
2. Local `.env` does not have `PUBLIC_BASE_URL` (the deployed `https://<service>.onrender.com` URL) or `TELEGRAM_WEBHOOK_SECRET` set.
3. Therefore `setWebhook` has not yet been executed against the production Render URL.

## 3. Exact Registration Command & Where to Run It
Execute the registration command **inside Render Shell for `res-02-web`** (where `PUBLIC_BASE_URL`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_WEBHOOK_SECRET` are set in Render's environment) — or locally after exporting the exact production `PUBLIC_BASE_URL` (`https://...`) and `TELEGRAM_WEBHOOK_SECRET` matching Render:

```bash
python scripts/register_telegram_webhook.py --action set
python scripts/register_telegram_webhook.py --action info
```

Expected `--action info` output after registration:
- `ok`: `True`
- `url`: `https://<your-render-service>.onrender.com/webhooks/telegram`
- `last_error_message`: `None`

> **Note:** Successful webhook registration (`ok: True` with `url` set) only confirms Telegram knows where to POST updates. End-to-end message delivery must be verified separately by sending a message to the bot on Telegram after registration and confirming `POST /webhooks/telegram` returns `200` and delivers a reply.


## 4. Production `401 Unauthorized` Webhook Investigation
- **Authentication Flow:** `scripts/register_telegram_webhook.py --action set` sends `TELEGRAM_WEBHOOK_SECRET` as `secret_token` to Telegram's `setWebhook`. Telegram sends that value in `X-Telegram-Bot-Api-Secret-Token` to `POST /webhooks/telegram`, which `app/channels/telegram.py:verify_telegram_secret()` compares against `TELEGRAM_WEBHOOK_SECRET` via `hmac.compare_digest()`.
- **Root Cause of `401 Unauthorized`:** Either `TELEGRAM_WEBHOOK_SECRET` is unset/empty in Render's `res-02-web` environment (causing fail-closed `401` in `APP_ENV=production`), or the `TELEGRAM_WEBHOOK_SECRET` on Render does not match the `secret_token` registered with Telegram.
- **Diagnostic Logging Added:** `verify_telegram_secret()` logs boolean-only diagnostics (`telegram_webhook_auth secret_configured=<bool> header_present=<bool> authenticated=<bool>`) without exposing secret values, lengths, or hashes, and `validate_startup_environment()` logs `telegram_webhook_secret_missing_in_production` if unset in production.
- **Latest Test Results:**
  - `tests/test_telegram_production.py`: **3 passed in 5.96s**.
  - Full `pytest` suite: **262 passed in 18.66s**.
