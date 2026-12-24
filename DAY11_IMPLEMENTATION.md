# Day 11 — Human Approval (HITL) & Guardrails Implementation

## 1. What Was Implemented
- **`app/guardrails.py`:** Deterministic input validation, E.164 phone normalization, config/policy-backed operating hours lookup, datetime validation, and HITL approval rule evaluation.
- **`app/state.py`:** Extended `AgentState` with `requires_approval`, `approval_status` (`pending` / `approved` / `rejected`), `approval_reason`, `pending_reservation`, `manager_feedback`, `manager_id`, and `executed_tool_call_ids`.
- **`app/graph.py`:** Added `approval_check`, `human_approval` (LangGraph `interrupt()` + `Command(resume=...)`), and `run_tools` (which enforces `trusted_manager_approval` and deduplicates `save_reservation` execution).
- **`app/api.py`:** Updated `POST /approve` to detect active LangGraph interrupts and resume via `Command(resume=...)` while maintaining backward compatibility for `NEEDS_APPROVAL` message gates.

## 2. HITL Approval Workflow & Conditions
Manager approval is mandatory before executing `save_reservation` (`create` / `update`) when any of the following apply:
1. **Party size > 10** (`party_size > 10`).
2. **Private dining area** (`"private"` in `special_requests`).
3. **Deposit / advance payment** (`"deposit"`, `"advance payment"`, or `"prepayment"` in `special_requests`).

Outbound customer messages (`send_message`, `send_whatsapp_message`) also remain gated via `NEEDS_APPROVAL`.

### How Interruption & Resumption Work
1. `approval_check` validates all tool arguments first; invalid inputs are rejected immediately with a `ToolMessage` before any tool runs.
2. For sensitive `save_reservation` calls, `approval_check` sets `requires_approval=True`, `approval_status="pending"`, `approval_reason`, and `pending_reservation`.
3. `human_approval` calls LangGraph `interrupt(payload)`, pausing execution in the `MemorySaver` checkpoint.
4. A manager approves or rejects via `Command(resume={"approved": True | False, "approved_by": "...", "feedback": "..."})`.
5. If approved, `run_tools` executes `save_reservation` inside `trusted_manager_approval(manager_id)` and records the `tool_call_id` in `executed_tool_call_ids` to prevent duplicate execution.
6. If rejected, `approval_status` becomes `"rejected"`, a rejection `ToolMessage` is appended, and the booking tool **never** executes.

### Example Usage (Pause & Resume)
```python
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from app.graph import build_graph

graph = build_graph()
config = {"configurable": {"thread_id": "guest-thread-101"}}

# 1. Pauses at human_approval when party_size > 10
paused = graph.invoke(
    {"messages": [HumanMessage(content="Book a table for 12 tomorrow at 7 PM.")]},
    config=config,
)

# 2. Resume with explicit manager decision
resumed = graph.invoke(
    Command(resume={"approved": True, "approved_by": "Manager_01", "feedback": "Approved"}),
    config=config,
)
```

## 3. Input Validation Guardrails & House Rules
- **Party Size (`validate_party_size`):** Strict `int` > 0 (rejects `0`, negatives, floats, booleans, and strings like `"five"`).
- **Phone Number (`validate_and_normalize_e164`):** Normalizes international numbers to E.164 (`^\+[1-9]\d{6,14}$`) across any country code; rejects invalid or local-only numbers before tools or WhatsApp API are called.
- **Date & Time (`validate_reservation_datetime` & `load_operating_hours`):** Reads operating hours and timezone from `config/client.yaml` (falling back to `knowledge/restaurant_policies.md`), fails safely if unconfigured, rejects past dates, and enforces the 90-minute slot end within closing time.
- **House Rules:** Table capacity, active status, and 90-minute overlap checks remain enforced deterministically by `find_available_tables` and `save_reservation`.

## 4. Files Changed & Dependencies
- **Created:** `app/guardrails.py`, `tests/test_day11_hitl_guardrails.py`, `DAY11_IMPLEMENTATION.md`
- **Modified:** `app/state.py`, `app/graph.py`, `app/api.py`, `tests/test_graph.py`
- **Dependencies Added:** None (pure Python E.164 & `zoneinfo` validation; existing LangGraph `interrupt`/`Command`).

## 5. Known Limitations
- `MemorySaver` is process-local; a persistent database checkpointer is recommended for multi-worker production deployments.
- `OfflineLLM` uses rule-based demo patterns; full natural-language slot extraction requires a configured `LLM_MODEL`.
