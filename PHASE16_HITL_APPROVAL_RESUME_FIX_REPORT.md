# Phase 16 — Manager Approval HITL Resume Fix Report

## 1. Root Cause
When a guest requested a sensitive booking (e.g. `party_size=12`) with a timezone-naive ISO timestamp (`"2026-12-31T19:00:00"`), `approval_check` in `app/graph.py` ran `validate_tool_call()`, which normalized `booking_time` to `"2026-12-31T19:00:00+05:30"`—**but `app/graph.py` discarded `sanitized_args`** (`_, validation_error = validate_tool_call(...)`).

When `POST /approve` resumed the interrupted graph via `Command(resume=...)`:
1. `human_approval` set `approved=True` and routed to `run_tools`.
2. `run_tools` passed the unsanitized `"2026-12-31T19:00:00"` to `save_reservation`.
3. `save_reservation` rejected the naive timestamp (`"booking_time must be an ISO 8601 timestamp with timezone."`).
4. `tools` routed back to `agent`, causing the LLM to emit a **brand new** `save_reservation` tool call ID, which hit `approval_check` again (after `run_tools` reset `approved=False`) and paused again as `pending_approval`.

Additionally, `extract_assistant_response()` in `app/channels/webchat.py` returned `"success"` on rejected `ToolMessage`s, and `POST /approve` in `app/api.py` did not reject missing/already-completed `thread_id`s with `404`.

## 2. Exact Files Changed
- `app/graph.py` — Applied `sanitized_args` from `validate_tool_call()` onto `call["args"]` in both `approval_check` and `run_tools` so `pending_action`, `pending_reservation`, and `save_reservation` receive normalized E.164 phones and timezone-aware `booking_time`s.
- `app/channels/webchat.py` — Updated `extract_assistant_response()` to propagate `"error"` and `"rejected"` statuses from current-turn `ToolMessage`s and `approval_status`.
- `app/api.py` — Updated `POST /approve` to return HTTP `404` when no active interrupt or `pending_action` exists for `thread_id` (preventing duplicate approvals and cross-thread approval).
- `tests/test_phase16_postgres_and_webchat.py` — Added `test_hitl_api_chat_and_approve_resumes_original_call_and_prevents_duplicates` and `test_hitl_api_rejection_does_not_insert_reservation`.
- `DAY16_IMPLEMENTATION.md` — Updated with HITL resume verification note.

## 3. Before vs. After Workflow
- **Before:** `/chat` (naive `booking_time`) -> `interrupt()` -> `/approve` -> `save_reservation` rejects naive `booking_time` -> `agent` creates new `tool_call_id` -> `interrupt()` again (`pending_approval`).
- **After:** `/chat` -> `approval_check` sanitizes `booking_time` (`+05:30`) & `guest_phone` -> `interrupt()` -> `/approve` (`Command(resume=...)`) -> `run_tools` executes original `tool_call_id` once inside `trusted_manager_approval(manager_id)` -> PostgreSQL `INSERT` (`confirmed`) -> `status: "success"`; repeated `/approve` returns `404`.

## 4. Verification & Remaining Limitations
- **Mocked PostgreSQL + FastAPI `TestClient` tests:** All `236` pytest tests pass (`tests/test_phase16_postgres_and_webchat.py` verifies the exact `day16-large-group-booking-001` flow).
- **Live Docker PostgreSQL verification:** Must be re-run on the Docker host (`docker compose up -d --build`) because Docker Engine is not installed on this local Windows environment.
