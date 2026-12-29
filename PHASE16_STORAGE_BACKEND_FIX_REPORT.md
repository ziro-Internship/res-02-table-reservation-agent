# Phase 16 — PostgreSQL Storage Backend & WebChat Reliability Fix Report

## 1. Root Cause
In Docker (`docker-compose.yml`), `./data` is mounted read-only (`/app/data:ro`) while `appuser` runs as a non-root user. `find_available_tables`, `get_reservation_by_phone`, and `save_reservation` remained hardcoded to local CSV paths, causing `save_reservation` to fail with `OSError: [Errno 30] Read-only file system: '/app/data/.reservations.csv.lock'` even though PostgreSQL was healthy and seeded.

## 2. Files Changed
- `app/db.py` — Added `pg_find_available_tables()`, `pg_get_reservation_by_phone()`, and `pg_save_reservation()` with parameterized SQL, `SELECT ... FOR UPDATE` row locking, `with conn.transaction():`, 90-minute overlap checks, and `trusted_manager_approval` enforcement.
- `app/tools/reservation_tools.py` — Dispatches `find_available_tables` and `get_reservation_by_phone` to PostgreSQL when `is_database_configured()` is `True`, preserving CSV when `DATABASE_URL` is unset.
- `app/tools/save_reservation.py` — Dispatches `save_reservation` to PostgreSQL when `is_database_configured()` is `True` (never falling back to CSV on DB errors).
- `app/channels/webchat.py` — Updated `extract_assistant_response()` to inspect current-turn `ToolMessage`s and return `status="error"` when a tool reports `status == "error"`; updated `handle_webchat_message()` to accept independent `sender_id` and `thread_id`.
- `app/api.py` — Updated `POST /chat` to preserve independently supplied `sender_id` and `thread_id` without overwriting `thread_id`.
- `tests/test_phase16_postgres_and_webchat.py` — Added regression tests for PostgreSQL CRUD, DB failure non-fallback, WebChat error propagation, and independent `sender_id`/`thread_id`.
- `DAY16_IMPLEMENTATION.md` — Updated with the PostgreSQL storage backend architecture.

## 3. Storage Backend Selection & CSV Compatibility
- When `DATABASE_URL` is set (`is_database_configured() == True`), all reservation reads and writes go through PostgreSQL (`psycopg` + parameterized SQL). Failures return `status: "error"` and never fall back to CSV.
- When `DATABASE_URL` is unset, the existing CSV + file-lock implementation runs unchanged for local development, `evals/run_evals.py`, and offline tests.

## 4. Remaining Limitations
- Docker Engine / Docker Compose are not installed on this local Windows host, so live container runtime persistence (`docker compose up -d` + `docker compose restart web`) must be verified on a Docker-enabled host.
