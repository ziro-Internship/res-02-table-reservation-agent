# Agent Architecture Design (Day 5)

> Architecture specification for the **WhatsApp-First Table Reservation Agent** (`res-02-table-reservation-agent`), built in the **Ziro.digital 20-Day Agent Internship**.
> **Status:** Design specification only. The state schema, tools, and LangGraph workflow described below represent the target architecture aligned with `PROBLEM.md`, `DATA_SCHEMA.md`, and `DATA_CARD.md`, and are not yet implemented in application code.

---

## A. System Overview

### What the Agent Does
The Table Reservation Agent is a conversational AI assistant that automates restaurant and café table booking operations over WhatsApp. It handles:
- Checking real-time table availability against physical table inventory and existing reservations.
- Creating new table reservations.
- Modifying existing reservations (date, time, party size, or special requests).
- Cancelling reservations and freeing table slots.
- Sending WhatsApp confirmations, updates, and reminders.
- Pausing sensitive requests for explicit restaurant manager approval.

### Primary Users
1. **Dining Guest (Customer):** Interacts with the agent via WhatsApp to check open tables, book, modify, or cancel a reservation, and receive confirmations or status updates.
2. **Restaurant Manager:** Receives escalated approval requests when a booking triggers a sensitive rule, and approves or rejects them before the booking is finalized.

### WhatsApp Interaction Flow
A guest sends a natural-language WhatsApp message (e.g., *"Hi, can I book a table for 4 tomorrow at 7:30 PM?"*). The API/channel layer maps the guest's WhatsApp phone number (`guest_phone`) to a persistent conversation `thread_id`, invokes the LangGraph agent, and delivers the agent's reply back to the guest over WhatsApp.

### Why LangGraph Is Suitable
- **Stateful Multi-Turn Conversations:** Guests often provide incomplete details (e.g., missing date or party size); LangGraph preserves extracted slots across turns via a shared `TypedDict` state and checkpointer.
- **Deterministic Tool Routing:** Separates LLM reasoning (`agent` node) from deterministic Python/data execution (`tools` node), ensuring the LLM never guesses availability.
- **Native Human-in-the-Loop (HITL):** LangGraph's `interrupt()` and checkpoint resumption allow the graph to pause safely at `manager_approval`, wait hours or minutes for a human manager's decision, and resume the exact same `thread_id` without losing context.

---

## B. Agent State Definition

The shared LangGraph state (`AgentState`) tracks conversation history, extracted reservation parameters, tool outputs, and human approval status across turns.

```python
# Illustrative architecture snippet (not yet implemented)
from typing import Annotated, Any, Literal, Optional, TypedDict
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    guest_phone: str
    intent: Optional[
        Literal[
            "create_reservation",
            "modify_reservation",
            "cancel_reservation",
            "check_availability",
            "general_query",
        ]
    ]
    party_size: Optional[int]
    reservation_date: Optional[str]
    reservation_time: Optional[str]
    section: Optional[Literal["indoor", "outdoor", "AC", "family"]]
    special_requests: Optional[str]
    reservation_id: Optional[str]
    available_tables: list[dict[str, Any]]
    requires_manager_approval: bool
    approval_reason: Optional[str]
    manager_approval_status: Optional[Literal["pending", "approved", "rejected"]]
    tool_result: Optional[dict[str, Any]]
    final_response: Optional[str]
```

### State Field Descriptions

| Field | Type | Purpose |
|---|---|---|
| `messages` | `list[BaseMessage]` | Full multi-turn conversation history (`HumanMessage`, `AIMessage`, `ToolMessage`). |
| `guest_phone` | `str` | Guest's WhatsApp phone number used to identify bookings and send replies. |
| `intent` | `Optional[str]` | Classified user goal: `create_reservation`, `modify_reservation`, `cancel_reservation`, `check_availability`, or `general_query`. |
| `party_size` | `Optional[int]` | Number of guests for the reservation (`>= 1`). |
| `reservation_date` | `Optional[str]` | Requested booking date (e.g., `YYYY-MM-DD` in `Asia/Kolkata`). |
| `reservation_time` | `Optional[str]` | Requested booking time (e.g., `HH:MM` within operating hours). |
| `section` | `Optional[str]` | Preferred seating section: `indoor`, `outdoor`, `AC`, or `family`. |
| `special_requests` | `Optional[str]` | Notes such as private area, deposit inquiry, high chair, birthday, or dietary needs. |
| `reservation_id` | `Optional[str]` | UUID of an existing reservation when modifying, cancelling, or approving. |
| `available_tables` | `list[dict]` | Candidate tables returned by `find_available_tables` (`table_id`, `capacity`, `section`). |
| `requires_manager_approval` | `bool` | Flag set to `True` when any mandatory manager approval rule is triggered. |
| `approval_reason` | `Optional[str]` | Human-readable explanation of why manager approval is required. |
| `manager_approval_status` | `Optional[str]` | Current HITL decision state: `pending`, `approved`, or `rejected`. |
| `tool_result` | `Optional[dict]` | Structured payload returned by the most recently executed tool. |
| `final_response` | `Optional[str]` | Final message prepared by the agent for delivery to the guest. |

---

## C. Tools and Responsibilities

> **Architecture Note:** All four tools below are planned interfaces aligned with `DATA_SCHEMA.md` (`data/tables.csv` and `data/reservations.csv`). They are not implemented yet.

### 1. `find_available_tables`
- **Purpose:** Deterministically check which physical tables are open for a requested date, time, party size, and optional section.
- **Critical Rule:** The LLM must **never** calculate availability or decide which time slots are free. All capacity, operating-hour, and overlap checks must be executed by Python/data logic.
- **Input Parameters:**
  - `reservation_date: str` (`YYYY-MM-DD`)
  - `reservation_time: str` (`HH:MM`, `Asia/Kolkata`)
  - `party_size: int` (`>= 1`)
  - `section: Optional[str]` (`indoor`, `outdoor`, `AC`, `family`)
- **Output:**
  - `{"available": bool, "tables": [{"table_id": str, "capacity": int, "section": str}], "reason": Optional[str]}`
- **Responsibilities:**
  - Validate requested time against restaurant operating hours (`11:00–23:00` `Asia/Kolkata`, last booking `21:30` per `DATA_SCHEMA.md`).
  - Filter `tables` where `is_active == true`, `capacity >= party_size`, and `section` matches (if specified).
  - Cross-reference `reservations` to exclude any `table_id` with a `confirmed` reservation overlapping the 90-minute slot window.
- **When Invoked:** During `check_availability`, `create_reservation`, or `modify_reservation` once `party_size`, `reservation_date`, and `reservation_time` are known.
- **Validation & Error Handling:** Reject past dates/times, non-positive `party_size`, invalid `section` values, or out-of-hours times with a clear structured `reason` so the agent can ask the guest for an alternative.

### 2. `save_reservation`
- **Purpose:** Create a new reservation, update an existing reservation, cancel a reservation, or persist an approved reservation.
- **Critical Rule:** **Never** save a reservation that requires manager approval as `confirmed` until `manager_approval_status == "approved"`.
- **Input Parameters:**
  - `action: Literal["create", "update", "cancel"]`
  - `reservation_id: Optional[str]` (required for `update` and `cancel`)
  - `guest_name: Optional[str]`
  - `guest_phone: str`
  - `party_size: Optional[int]`
  - `booking_time: Optional[str]` (ISO 8601 with `+05:30`)
  - `table_id: Optional[str]`
  - `special_requests: Optional[str]`
  - `approval_required: bool`
  - `approved_by: Optional[str]`
- **Output:**
  - `{"success": bool, "reservation_id": str, "status": str, "table_id": Optional[str], "error": Optional[str]}`
- **Responsibilities:**
  - On `create`: Re-verify table availability and capacity, assign a UUID v4 `reservation_id`, and persist as `confirmed` (only if `approval_required == False` or `approved_by` is present).
  - On `update`: Re-verify availability for the updated `booking_time`/`party_size` and update `updated_at`.
  - On `cancel`: Set `status = "cancelled"` and refresh `updated_at`, freeing the table slot.
- **When Invoked:** Only after availability is confirmed (for `create`/`update`), target booking is identified (for `update`/`cancel`), and any required manager approval has been granted.
- **Validation & Error Handling:** Prevent double-booking race conditions by re-checking overlaps at write time; reject invalid foreign keys (`table_id`), capacity mismatches, or missing `reservation_id` on `update`/`cancel`.

### 3. `get_reservation_by_phone`
- **Purpose:** Look up existing reservations associated with a guest's WhatsApp phone number.
- **Input Parameters:**
  - `guest_phone: str`
  - `include_cancelled: bool = False`
- **Output:**
  - `{"found": bool, "reservations": [{"reservation_id": str, "guest_name": str, "party_size": int, "booking_time": str, "table_id": str, "status": str, "special_requests": str}]}`
- **Responsibilities:**
  - Query `reservations` matching `guest_phone`.
  - Return active (`confirmed` / `pending_approval`) bookings so the agent can confirm which reservation the guest wants to modify or cancel.
- **When Invoked:** At the start of `modify_reservation`, `cancel_reservation`, or when a guest asks *"What is my booking status?"*.
- **Validation & Error Handling:** Validate phone format; if multiple bookings exist for the same phone number, return all matches so the agent asks the guest to clarify which date/time they mean before calling `save_reservation`.

### 4. `send_whatsapp_message`
- **Purpose:** Deliver formatted outbound WhatsApp messages to the guest.
- **Input Parameters:**
  - `guest_phone: str`
  - `message_type: Literal["confirmation", "modification", "cancellation", "reminder", "availability", "approval_update"]`
  - `body: str`
  - `reservation_id: Optional[str]`
- **Output:**
  - `{"sent": bool, "message_id": Optional[str], "error": Optional[str]}`
- **Responsibilities:**
  - Send booking confirmations (only after `save_reservation` succeeds with `confirmed`), modification/cancellation notices, scheduled reminders, availability summaries, or manager approval decisions.
- **When Invoked:** After a reservation state change is persisted or when notifying a guest of a manager's approval/rejection decision.
- **Validation & Error Handling:** Never send a `confirmation` message if `save_reservation` failed or if the booking is still `pending_approval`. Validate `guest_phone` and non-empty `body`.

---

## D. Graph Architecture and Nodes

The agent uses a **LangGraph ReAct** loop augmented with a deterministic Human-in-the-Loop approval node:

1. **`agent` (LLM Reasoning Node)**
   - Reads `messages` and current `AgentState`.
   - Understands guest intent (`create_reservation`, `modify_reservation`, `cancel_reservation`, `check_availability`, `general_query`).
   - Extracts entities (`party_size`, `reservation_date`, `reservation_time`, `section`, `special_requests`).
   - Asks clarifying questions when required details are missing (instead of guessing).
   - Evaluates whether a sensitive condition applies (`requires_manager_approval` and `approval_reason`).
   - Emits tool calls when data lookup or persistence is needed, or composes `final_response` when ready to reply.

2. **`tools` (Tool Execution Node)**
   - Executes the tool(s) requested by `agent` (`find_available_tables`, `get_reservation_by_phone`, `save_reservation`, `send_whatsapp_message`).
   - Updates `available_tables` and `tool_result` in `AgentState`, appends `ToolMessage` results, and returns control to `agent`.

3. **`manager_approval` (Human-in-the-Loop Gateway)**
   - Intercepts sensitive reservation writes before `save_reservation` executes.
   - Sets `manager_approval_status = "pending"` and calls LangGraph `interrupt()` with a structured summary (`guest_phone`, `party_size`, `reservation_date`, `reservation_time`, `special_requests`, `approval_reason`).
   - Pauses graph execution until the restaurant manager submits an `approved` or `rejected` decision.

4. **`END` (Terminal Node)**
   - Concludes the current graph turn once `agent` has produced `final_response` and no further tool calls or approvals are pending.

---

## E. Conditional Routing Logic

### Routing Rules
- **`agent` -> `tools`:** When `agent` emits a tool call that does **not** require manager approval (e.g., `find_available_tables`, `get_reservation_by_phone`, or a standard `save_reservation` / `send_whatsapp_message`).
- **`agent` -> `manager_approval`:** When `agent` requests `save_reservation` (create or modify) and `requires_manager_approval` is `True` (and `manager_approval_status != "approved"`).
- **`agent` -> `END`:** When `agent` has no tool calls and is ready to send `final_response` to the guest.
- **`tools` -> `agent`:** Always return to `agent` after tool execution so the LLM can interpret `tool_result` and decide the next step.
- **`manager_approval` -> `tools`:** When the manager approves (`manager_approval_status == "approved"`), allowing `save_reservation` to execute.
- **`manager_approval` -> `agent`:** When the manager rejects (`manager_approval_status == "rejected"`), so `agent` can inform the guest politely without saving a confirmed booking.

### Routing Pseudocode

```python
# Illustrative routing logic (not yet implemented)
def route_from_agent(state: AgentState) -> str:
    last_message = state["messages"][-1]
    tool_calls = getattr(last_message, "tool_calls", [])

    if not tool_calls:
        return "END"

    for call in tool_calls:
        if call["name"] == "save_reservation" and state.get("requires_manager_approval"):
            if state.get("manager_approval_status") != "approved":
                return "manager_approval"

    return "tools"


def route_after_approval(state: AgentState) -> str:
    if state.get("manager_approval_status") == "approved":
        return "tools"
    return "agent"
```

---

## F. Human-in-the-Loop (HITL) Approval

### Mandatory Approval Conditions
Manager approval is **strictly required** before confirming any reservation that involves:
1. **Group reservations with more than 10 guests** (`party_size > 10`).
2. **Private-room or private-area booking requests** (detected in `special_requests` or guest message).
3. **Any reservation requiring a deposit** (deposit policy or advance payment request).

### How the Approval Workflow Operates
1. **Setting the Flag and Reason:** When any of the three conditions is detected, `requires_manager_approval` is set to `True` and `approval_reason` records the exact trigger (e.g., `"Party size 12 exceeds 10-guest auto-approval limit"`).
2. **Entering Pending State & Pausing with `interrupt()`:** Before `save_reservation` runs, routing sends execution to `manager_approval`. The node sets `manager_approval_status = "pending"` and invokes LangGraph `interrupt(...)`, persisting the full state in the checkpointer.
3. **Communicating Pending Status to the Guest:** While awaiting review, the guest is informed that their request has been forwarded to the restaurant manager for approval and is **not yet confirmed**.
4. **Manager Decision & Checkpoint Resumption:** Using the same `thread_id`, the manager's interface (e.g., `POST /approve` or dashboard action) resumes the graph with `manager_approval_status = "approved"` or `"rejected"`.
5. **Why `save_reservation` Must Not Run Before Approval:** Executing `save_reservation` prior to `manager_approval` would risk locking a table or marking a sensitive booking as `confirmed` without authorization.
6. **Handling Rejection:** If `manager_approval_status == "rejected"`, the graph routes back to `agent` (skipping `save_reservation` for confirmation). Rejected requests are **never** saved as `confirmed`; if a `pending_approval` record exists in storage, it transitions to `cancelled` per `DATA_SCHEMA.md`, and `agent` notifies the guest with alternative options.

---

## G. Complete Graph Lifecycle

### 1. New Reservation
- **Normal Path:** Guest sends booking request -> `agent` checks if date, time, and `party_size` are present (asks if missing) -> `agent` calls `find_available_tables` -> `tools` returns open tables -> `agent` checks approval triggers (`False`) -> `agent` calls `save_reservation` -> `tools` saves `confirmed` booking -> `agent` calls `send_whatsapp_message` -> `agent` replies -> `END`.
- **Exception Path:** No tables available for requested slot -> `find_available_tables` returns `available: false` -> `agent` suggests alternative times or sections -> `END`.

### 2. Existing Reservation Modification
- **Normal Path:** Guest asks to change time/date/party size -> `agent` calls `get_reservation_by_phone` -> `tools` returns matching booking -> `agent` calls `find_available_tables` for the new slot -> `tools` confirms availability -> if no approval trigger, `save_reservation` (`action="update"`) persists change -> `send_whatsapp_message` sends update -> `END`.
- **Exception Path:** Multiple bookings found -> `agent` asks guest to clarify which booking to modify; or modified `party_size > 10` -> routes through `manager_approval` before `save_reservation`.

### 3. Reservation Cancellation
- **Normal Path:** Guest asks to cancel -> `agent` calls `get_reservation_by_phone` -> `tools` returns booking -> `agent` verifies target booking and calls `save_reservation` (`action="cancel"`) -> `tools` sets `status="cancelled"` -> `send_whatsapp_message` confirms cancellation -> `END`.
- **Exception Path:** No active reservation found for `guest_phone` -> `agent` informs guest and asks if they booked under a different phone number -> `END`.

### 4. Availability Enquiry
- **Normal Path:** Guest asks *"Do you have a table for 4 at 8 PM?"* -> `agent` calls `find_available_tables` -> `tools` returns matching tables -> `agent` summarizes available options and asks if the guest would like to book -> `END`.
- **Exception Path:** Guest omits `party_size` or time -> `agent` asks clarifying question directly (`agent` -> `END`) without calling `find_available_tables`.

### 5. Manager Approval Workflow
- **Normal Path (Approved):** Guest requests table for 12 (or private area, or deposit) -> `agent` checks availability via `find_available_tables` -> `agent` sets `requires_manager_approval = True` and attempts `save_reservation` -> router intercepts and sends to `manager_approval` -> `interrupt()` pauses with `manager_approval_status = "pending"` -> manager approves -> resumes to `tools` (`save_reservation` with `approved_by`) -> `agent` sends WhatsApp confirmation via `send_whatsapp_message` -> `END`.
- **Exception Path (Rejected):** Manager rejects -> `manager_approval_status = "rejected"` -> routes back to `agent` -> `agent` informs guest via `send_whatsapp_message` / reply that the request could not be approved and offers alternatives -> `END`.

---

## H. Mermaid Architecture Diagram

```mermaid
graph TD
    User(["Guest WhatsApp Message"]) --> Agent["Agent Node (LLM Reasoning)"]
    Agent --> Route{"Routing Decision"}

    Route -->|"Direct Response / Clarify"| End(["END"])
    Route -->|"Read-Only or Standard Tool"| Tools["Tools Node"]
    Route -->|"save_reservation"| ApprovalCheck{"Approval Required?"}

    ApprovalCheck -->|"No"| Tools
    ApprovalCheck -->|"Yes (>10 guests, Private Area, Deposit)"| Manager["Manager Approval Node (interrupt / pending)"]

    Manager -->|"Approved"| Tools
    Manager -->|"Rejected"| Agent

    subgraph ToolSet["Planned Tools"]
        T1["find_available_tables"]
        T2["get_reservation_by_phone"]
        T3["save_reservation"]
        T4["send_whatsapp_message"]
    end

    Tools -.-> ToolSet
    Tools -->|"ToolMessage + tool_result"| Agent
```

---

## I. Safety and Business Rules

The following rules are non-negotiable across all agent and tool layers:
1. **Never double-book a table:** Always enforce 90-minute slot overlap checks on `confirmed` reservations before saving.
2. **Never invent availability:** Only report tables and slots returned by `find_available_tables`.
3. **Never automatically approve sensitive reservations:** Groups `> 10`, private-area bookings, and deposit requests must pause at `manager_approval`.
4. **Never save a pending or rejected reservation as confirmed:** Only `approved` or non-approval-required bookings may be persisted as `confirmed`.
5. **Never modify or cancel a reservation without identifying the correct booking:** Always resolve `reservation_id` via `get_reservation_by_phone` (and clarify if multiple exist).
6. **Never send a false booking confirmation:** `send_whatsapp_message` (`confirmation`) may only run after `save_reservation` returns `success: true` and `status: "confirmed"`.
7. **Always validate opening hours and table capacity:** Enforce `11:00–23:00` (`Asia/Kolkata`), `is_active == true`, and `party_size <= capacity`.
8. **Use Python/data logic for availability calculations, not the LLM:** Keep all scheduling math deterministic.
9. **Maintain clear separation between reasoning and tool execution:** The LLM decides *when* to call tools and *how* to respond; Python tools own all data reads, writes, and validations.

---

## J. Future Implementation Roadmap

Planned implementation sequence for upcoming internship days (not implemented today):

1. **Define LangGraph state:** Implement `AgentState` in `app/state.py`.
2. **Implement Python tools:** Build `find_available_tables`, `save_reservation`, `get_reservation_by_phone`, and `send_whatsapp_message` in `app/tools/` backed by `data/tables.csv` and `data/reservations.csv`.
3. **Implement agent node:** Configure system prompts (`app/prompts/system.md`) and LLM tool binding in `app/graph.py`.
4. **Implement conditional routing:** Add `route_from_agent` and `route_after_approval` edges in `app/graph.py`.
5. **Implement manager approval interrupts:** Add `manager_approval` with LangGraph `interrupt()` and checkpoint resumption.
6. **Connect WhatsApp messaging:** Wire `app/api.py` endpoints (`/chat`, `/approve`) and WhatsApp channel integration.
7. **Test end-to-end workflows:** Add unit, graph, and evaluation tests covering booking, modification, cancellation, and HITL approval scenarios.
