# Day 16 — Docker Containerization & Deployment

## 1. Initial Architecture Assessment
- **FastAPI Entry Point:** `app/api.py` (`app.api:app`), running on port `8000` via `uvicorn`.
- **Python Version:** `3.12-slim` in `Dockerfile` and `3.12` in `.github/workflows/tests.yml`.
- **Database & Seeding:** Prior to Day 16, no PostgreSQL driver (`psycopg`), schema initialization, or `DATABASE_URL` existed; data lived in `data/tables.csv` (50 tables) and `data/reservations.csv` (200 reservations).
- **Scheduler (APScheduler):** Not implemented in the repository (documented as a remaining limitation; no false scheduler claim is made).
- **Docker Tooling:** `docker` and `docker compose` are not installed on the local Windows host, so live container build/up verification remains pending on a Docker-enabled host or CI runner.

## 2. Files Modified & Created
- **Created:**
  - `.dockerignore` — excludes `.env`, `.env.*`, `.git/`, `.github/`, `.venv/`, `__pycache__/`, `.pytest_cache/`, IDE files, and build artifacts.
  - `app/db.py` — `psycopg[binary]` connection helper, `SCHEMA_SQL` (`tables` and `reservations` matching `DATA_SCHEMA.md`), `wait_for_db()`, idempotent `init_schema_and_seed()` (`ON CONFLICT DO NOTHING`), `check_database_health()`, and PostgreSQL CRUD/availability operations (`pg_find_available_tables`, `pg_get_reservation_by_phone`, `pg_save_reservation`) used whenever `DATABASE_URL` is configured.
  - `app/graph.py`, `app/channels/webchat.py`, `app/api.py` — Sanitize tool arguments (`booking_time` timezone, E.164 `guest_phone`) before `interrupt()`/`run_tools`, propagate `error`/`rejected` tool statuses, and return `404` on duplicate or invalid `/approve` `thread_id`s.
  - `tests/test_day16_docker_db.py` — unit tests for `/health` (200/503), idempotent seeding, `.dockerignore`, `Dockerfile`, and `docker-compose.yml`.
  - `DAY16_IMPLEMENTATION.md` — Day 16 assessment, architecture, and deployment guide.
- **Modified:**
  - `Dockerfile` — `python:3.12-slim`, `libpq5`, non-root `appuser`, layer-cached `requirements.txt`, runtime copy of `app/`, `config/`, `data/`, `knowledge/`, `EXPOSE 8000`, `uvicorn app.api:app --host 0.0.0.0 --port 8000`.
  - `docker-compose.yml` — coordinated `db` (`postgres:15-alpine`, `pg_isready` health check, named volume `postgres_data`, internal `res_network`, no public DB port) and `web` (`build: .`, `env_file: .env`, `DATABASE_URL` targeting `@db:5432/`, `depends_on: db: condition: service_healthy`, read-only `./config` and `./data` mounts, `/health` check).
  - `app/api.py` — FastAPI `lifespan` initializing/seeding PostgreSQL when `DATABASE_URL` is configured, and `/health` verifying `SELECT 1` (`200` healthy / `503` unhealthy; preserves `{"ok": true}` when `DATABASE_URL` is unset).
  - `requirements.txt` — added `psycopg[binary]>=3.2`.
  - `.env.example` — added `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `DATABASE_URL` placeholders.
  - `tests/conftest.py` — ensures `DATABASE_URL=""` during offline `pytest` runs.

## 3. Production Deployment Guide
1. **Build & Start:**
   ```powershell
   docker compose config
   docker compose build
   docker compose up -d
   docker compose ps
   ```
2. **Stop (Preserving `postgres_data` Volume):**
   ```powershell
   docker compose down
   ```
3. **Environment & Secrets:** Provide `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL` (`postgresql://<user>:<password>@db:5432/<db>`), `LLM_MODEL`, `GOOGLE_API_KEY`, `EMBEDDING_MODEL`, and optional `LANGFUSE_*` / `TELEGRAM_BOT_TOKEN` variables via `.env` or host secret manager (never baked into the image). Only **WebChat** (`POST /chat`) and **Telegram** (`POST /webhooks/telegram`) are supported; WhatsApp runtime routes and tools are disabled.
4. **Backups & HTTPS:** Schedule `pg_dump` backups against `postgres_data`, terminate HTTPS at a reverse proxy or cloud platform (Render / Fly.io / DigitalOcean), and configure `/health` as the platform health check.
5. **Rollback:** Tag images by Git SHA and redeploy the previous image tag while keeping `postgres_data` intact.

## 4. Remaining Blockers
- **Docker Engine / Docker Compose unavailable locally:** `docker compose config`, `docker compose build`, `docker compose up -d`, and live containerized PostgreSQL persistence tests must be executed on a host with Docker installed.
- **APScheduler:** Three-hour reminder scheduling is not implemented in the current codebase.

## 5. Manager Approval & Rejection Response Fix
- **`app/channels/webchat.py`:** `extract_assistant_response()` now constructs a deterministic confirmation message (`_extract_approved_reservation_reply()`) when `approval_status == "approved"` and a `save_reservation` `ToolMessage` in the current turn succeeds (`confirmed` / `updated`), including approval confirmation, guest name, party size, formatted booking date/time, table ID, and reservation ID. When a current-turn manager rejection occurs (`tool_status == "rejected"` and `approval_status == "rejected"`), `format_manager_rejection_reply()` returns an unambiguous rejection message stating that the manager rejected the request and the reservation was not confirmed, ignoring any stale pending-approval LLM text.
- **`app/api.py`:** `POST /approve` uses `format_manager_rejection_reply(body.feedback)` for non-interrupt rejections as well, keeping `status`, `approval_status`, `reply`, `response`, and `pending_action` consistent.
