# Phase 16 — Manager Approval & Rejection Response Fix Report

## 1. Root Cause
After `POST /approve` resumed an interrupted LangGraph execution via `Command(resume=...)`:
1. On approval (`approve=True`), `human_approval` set `approval_status="approved"`, `run_tools` executed `save_reservation`, and the graph returned to `agent`, which invoked the LLM.
2. On rejection (`approve=False`), `human_approval` appended a `rejected` `ToolMessage`, set `approval_status="rejected"`, and returned to `agent`, which also invoked the LLM.
3. `extract_assistant_response()` in `app/channels/webchat.py` returned the last `AIMessage.content` verbatim. Because prior conversation turns and system instructions discussed manager approval, the LLM could still emit stale pending-approval wording (e.g., stating the request was still pending or not yet confirmed) even after the manager approved or rejected the booking.
4. Additionally, the non-interrupt rejection branch in `app/api.py` returned `"Okay, I won't do that."` instead of an explicit manager-rejection message.

## 2. Changes Made
- **`app/channels/webchat.py`**
  - Added `_format_booking_time()` and `_extract_approved_reservation_reply()` so that when `approval_status == "approved"` and a `save_reservation` `ToolMessage` in the current turn succeeds (`status` in `{"confirmed", "updated"}`), `extract_assistant_response()` returns a deterministic confirmation containing approval confirmation, `guest_name`, `party_size`, formatted booking date and time, `table_id` (when available), and `reservation_id` (when available), overriding any stale pending-approval LLM text.
  - Added `format_manager_rejection_reply()` so that when a current-turn rejection (`tool_status == "rejected"` and `approval_status == "rejected"`) occurs, `extract_assistant_response()` returns an unambiguous message stating that the restaurant manager rejected the request and the reservation was not confirmed (including `manager_feedback` when provided).
  - Scoped both checks to the current turn (after the last `HumanMessage`) so subsequent `/chat` turns on the same `thread_id` are unaffected by prior `approval_status` values.
- **`app/api.py`**
  - Updated the non-interrupt `not body.approve` branch in `POST /approve` to clear `pending_reservation`, store `manager_feedback`, and return `format_manager_rejection_reply(body.feedback)` consistently in both `reply` and `response` with `status="rejected"`, `approval_status="rejected"`, and `pending_action=None`.
- **`tests/test_phase16_postgres_and_webchat.py`**
  - Added `test_hitl_api_approval_and_rejection_ignore_stale_pending_llm_text` verifying that even when the LLM returns stale `"pending manager approval / not yet confirmed"` text after resume, `POST /approve` returns unambiguous confirmation (with guest name, party size, date/time, and table ID) on approval and unambiguous manager rejection (with feedback and `"not confirmed"`) on rejection, with no stale pending wording.
- **`DAY16_IMPLEMENTATION.md`**
  - Documented the Section 5 manager approval and rejection response fix.

## 3. Verification Results
- **Targeted tests** (`.\.venv\Scripts\python.exe -m pytest tests/test_phase16_postgres_and_webchat.py tests/test_api.py -v`): **20 passed in 6.71s**.
- **Full pytest suite** (`.\.venv\Scripts\python.exe -m pytest -q`): **237 passed in 21.00s** (offline test mode via `tests/conftest.py`).
- **Python syntax check** (`.\.venv\Scripts\python.exe -m py_compile app/api.py app/channels/webchat.py app/graph.py app/db.py`): **passed** (exit code 0).
- **Whitespace / diff check** (`git diff --check`): **passed** (exit code 0).
- **Ruff / Mypy:** Not run (not installed in `.venv`).

## 4. Remaining Limitations
- Live Docker container verification (`docker compose up -d` with live PostgreSQL and Gemini) was not performed in this environment because Docker Engine is not installed locally on Windows.
