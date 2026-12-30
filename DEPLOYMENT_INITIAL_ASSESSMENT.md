# Production Deployment — Initial Readiness Assessment

## 1. Existing Application Architecture
- **Entrypoint:** FastAPI application in `app/api.py` (`app.api:app`) with `lifespan` startup hook.
- **Orchestration:** LangGraph `StateGraph` in `app/graph.py` (`START -> agent -> approval_check -> human_approval | tools -> agent -> END`), compiled with `MemorySaver()` by default.
- **Configuration:** Centralized YAML loader in `app/config.py` (`CLIENT_CONFIG_PATH`, default `config/client.yaml`) supporting multi-client restaurant profiles (`Trattoria Bella`, `Bonsai Sushi`).
- **Guardrails & Tools:** `app/guardrails.py`, `app/tools/reservation_tools.py`, `app/tools/save_reservation.py`, and `app/tools/rag_tool.py` (`app/rag.py` + `knowledge/*.md`).
- **Storage:** `app/db.py` (`psycopg[binary]`) for PostgreSQL when `DATABASE_URL` is set, with CSV fallback when `DATABASE_URL` is unset.

## 2. Current API Endpoints (`app/api.py`)
- `GET /health`: Returns `{"ok": true}` when `DATABASE_URL` is unset, or checks `SELECT 1` (`200` / `503`) when configured.
- `POST /chat`: Accepts `{sender_id, thread_id, message}`, invokes `handle_webchat_message()`, and returns `ChatOut`.
- `POST /approve`: Accepts `{thread_id, approve, approved_by, feedback}` and resumes interrupted LangGraph checkpoints via `Command(resume=...)`.
- `POST /webhooks/telegram`: Accepts raw Telegram `Update` JSON, extracts `(sender_id, text)`, and invokes `handle_webchat_message()`.

## 3. Existing Telegram Integration Status
- **Inbound:** Basic text extraction exists in `app/channels/telegram.py` (`extract_telegram_message`), but `POST /webhooks/telegram` does **not** verify `X-Telegram-Bot-Api-Secret-Token` (`TELEGRAM_WEBHOOK_SECRET`), does **not** deduplicate `update_id`, and runs synchronously inside the webhook handler.
- **Outbound:** **Not implemented.** `get_telegram_bot_token()` exists, but no `sendMessage` client exists to deliver replies, confirmations, rejections, manager notifications, or reminders back to Telegram users.
- **Webhook Registration:** No setup script or CLI exists for registering/inspecting/removing the HTTPS webhook.

## 4. Existing WebChat Integration Status
- **Backend:** `POST /chat` and `app/channels/webchat.py` are implemented and tested.
- **Frontend:** **Missing.** No standalone public WebChat HTML/CSS/JS interface exists, nor is there a `GET /` route or `GET /api/v1/config` / `POST /api/v1/chat` endpoint for a browser client.
- **API Hardening:** CORS middleware and rate limiting are not yet configured in `app/api.py`.

## 5. Database Persistence Mechanism
- `app/db.py` uses `psycopg.connect(db_url)` per call (no connection pool) and `init_schema_and_seed()` on startup.
- **Production Risk:** `init_schema_and_seed()` currently runs `DELETE FROM reservations` and `DELETE FROM tables` if `active_client_config` changes, and seeds synthetic `data/reservations.csv` on startup. In production, startup must **never** delete reservations or overwrite an existing database with synthetic data.

## 6. LangGraph Checkpoint Persistence
- `app/graph.py` defaults to `MemorySaver()` (in-memory only).
- **Production Risk:** Pending `interrupt()` manager approvals and multi-turn conversation histories are lost on Render container restarts or redeploys. Needs durable PostgreSQL-backed checkpointing when `DATABASE_URL` is configured.

## 7. Reminder Scheduling Mechanism
- **Not implemented.** Searching `app/` for `reminder`, `apscheduler`, and `schedule` returned zero matches. Needs a durable PostgreSQL-tracked reminder service and a Render Cron Job entrypoint (`app/reminders.py` / `render.yaml`) so restarts never drop or duplicate reminders.

## 8. Missing Production Requirements
1. `render.yaml` Blueprint (Render Web Service + managed PostgreSQL + Cron Job for reminders).
2. `Dockerfile` dynamic `$PORT` binding (`0.0.0.0:${PORT:-8000}`) for Render while preserving port `8000` for local Docker Compose.
3. Non-destructive production database initialization (`APP_ENV=production` protection + `psycopg` connection pooling).
4. Durable PostgreSQL LangGraph checkpointer when `DATABASE_URL` is set.
5. Complete Telegram inbound security (`TELEGRAM_WEBHOOK_SECRET`, `update_id` deduplication) + async outbound `sendMessage` + manager notifications + webhook registration script.
6. Standalone public WebChat UI (`app/static/`), `POST /api/v1/chat`, `GET /api/v1/config`, CORS, and rate limiting.
7. Durable reservation reminder worker (`app/reminders.py`).
8. Production startup env validation, structured logging, and `RENDER_DEPLOYMENT.md` / `PRODUCTION_DEPLOYMENT_REPORT.md`.

## 9. Security Risks
- Unauthenticated `POST /webhooks/telegram` endpoint (no secret token header verification).
- Lack of CORS restrictions and rate limiting on public chat endpoints.
- Potential accidental deletion of production reservations if `init_schema_and_seed()` runs destructive client-switch cleanup in production.
- Missing startup validation for production secrets (`TELEGRAM_WEBHOOK_SECRET`, `DATABASE_URL`, `PUBLIC_BASE_URL`).

## 10. Files Requiring Modifications / Creation
- **Create:** `render.yaml`, `app/checkpointer.py`, `app/reminders.py`, `app/static/index.html`, `app/static/styles.css`, `app/static/app.js`, `scripts/init_db.py`, `scripts/register_telegram_webhook.py`, `RENDER_DEPLOYMENT.md`, `PRODUCTION_DEPLOYMENT_REPORT.md`, and production tests (`tests/test_telegram_production.py`, `tests/test_webchat_api.py`, `tests/test_production_health.py`, `tests/test_deployment_config.py`).
- **Modify:** `Dockerfile`, `.env.example`, `app/db.py`, `app/graph.py`, `app/channels/telegram.py`, `app/api.py`.
