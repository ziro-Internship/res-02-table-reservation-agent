# Agent Architecture Design — Table Reservation Agent

> Architecture specification for the **WhatsApp-First Table Reservation Agent** (`res-02-table-reservation-agent`), built in the **Ziro.digital 20-Day Agent Internship**.
> **Alignment:** Reflects the implemented Days 1–9 architecture across `app/state.py`, `app/graph.py`, `app/llm.py`, `app/prompts/system.py`, `app/tools/`, and `app/api.py`, as well as `PROBLEM.md` and `DATA_SCHEMA.md`.

---

## 1. System Overview

The **Table Reservation Agent** is a WhatsApp-first conversational AI assistant designed for restaurant and café managers and their dining guests. It automates routine table reservation workflows—checking table availability, creating bookings, updating or cancelling existing reservations, and preparing WhatsApp notifications—while enforcing deterministic data validation and human-in-the-loop (HITL) approval before sensitive actions execute.

- **Dining Guest (Customer):** Interacts conversationally via WhatsApp (or the FastAPI `/chat` / CLI interface) to check open tables, make a booking, modify an existing booking, or cancel a reservation.
- **Restaurant Manager:** Reviews and approves or rejects sensitive actions paused by the approval gate before execution.

---

## 2. Project Objectives

1. **Prevent double bookings:** All table availability and overlap checks are computed deterministically in Python against `data/tables.csv` and `data/reservations.csv`, never by the LLM.
2. **Eliminate manual notebook overhead:** Support end-to-end creation, lookup, modification, and cancellation of reservations via structured tools.
3. **Reduce no-shows:** Support WhatsApp confirmations and notifications through `send_whatsapp_message`.
4. **Enforce manager approval:** Require explicit human approval before confirming large-group bookings (`> 10` guests), private-area bookings, or deposit requests, and before dispatching outbound WhatsApp messages.
5. **Support offline and live LLM modes:** Work out of the box with `OfflineLLM` for tests/evals and seamlessly switch to a configured provider (`LLM_MODEL`) in production.

---

## 3. Agent Architecture

The system follows a **LangGraph ReAct + Approval Gate** architecture:

- **Interface Layer (`app/api.py` & `app/graph.py` CLI):** Receives user messages (`POST /chat`) and manager approval decisions (`POST /approve`), keyed by `thread_id` in LangGraph's `MemorySaver` checkpointer.
- **Prompt & LLM Layer (`app/prompts/system.py`, `app/llm.py`):** Dynamically injects restaurant configuration from `config/client.yaml` into `SYSTEM_TEMPLATE` and binds the registered `TOOLS` to either a configured chat model (`init_chat_model`) or `OfflineLLM`.
- **Orchestration Layer (`app/graph.py`, `app/state.py`):** Executes the `agent -> approval -> tools -> agent` loop until no further tool calls are needed or execution pauses for human approval.
- **Deterministic Tool & Storage Layer (`app/tools/`):** Performs all CSV reads/writes, schema validation, 90-minute overlap checks, and WhatsApp Cloud API requests.

---

## 4. `AgentState` Design

Defined in `app/state.py` using `TypedDict(total=False)` and LangGraph's `add_messages` reducer:

```python
class AgentState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    guest_phone: str | None
    guest_name: str | None
    party_size: int | None
    requires_approval: bool
    pending_action: dict[str, Any] | None
    approved: bool
```

| Field | Type | Purpose |
|---|---|---|
| `messages` | `Annotated[list[BaseMessage], add_messages]` | Appends `HumanMessage`, `AIMessage`, and `ToolMessage` objects without overwriting prior history. |
| `guest_phone` | `str \| None` | Optional guest WhatsApp phone number context for the conversation. |
| `guest_name` | `str \| None` | Optional guest name context. |
| `party_size` | `int \| None` | Optional requested party size context. |
| `requires_approval` | `bool` | Optional flag indicating whether manager approval is needed. |
| `pending_action` | `dict[str, Any] \| None` | Holds the intercepted risky tool call (`name`, `args`, `id`) while awaiting human approval. |
| `approved` | `bool` | Set to `True` by a manager/human decision to allow the pending tool call to proceed. |

---

## 5. Core Tools and Responsibilities

Registered in `app/tools/__init__.py` (`TOOLS`):

1. **`find_available_tables(party_size, reservation_date, reservation_time, section=None)`** (`app/tools/reservation_tools.py`)
   - Validates `party_size` (positive `int`), `YYYY-MM-DD` date, `HH:MM` time within `11:00–23:00` (`Asia/Kolkata`), and optional `section` (`indoor`, `outdoor`, `AC`, `family`).
   - Filters `data/tables.csv` for `is_active == true` and `capacity >= party_size`, excluding tables with overlapping `confirmed` reservations in `data/reservations.csv` (90-minute slot duration).
2. **`get_reservation_by_phone(phone_number)`** (`app/tools/reservation_tools.py`)
   - Normalizes `phone_number` (7–15 digits) and returns all matching reservations from `data/reservations.csv` sorted chronologically, enriched with seating `section` from `data/tables.csv`.
3. **`save_reservation(action, guest_phone, guest_name=None, party_size=None, booking_time=None, table_id=None, reservation_id=None, special_requests=None)`** (`app/tools/save_reservation.py`)
   - Handles `create`, `update`, and `cancel` operations with file locking (`_exclusive_reservation_lock`) and atomic CSV writes.
   - Re-validates active table status, integer capacity (`party_size <= capacity`), operating hours, and 90-minute slot overlaps.
   - Enforces manager approval via `_requires_approval(party_size, special_requests)` and `trusted_manager_approval(approved_by)`. Without trusted manager approval, sensitive bookings (`party_size > 10`, `private`, `deposit`, `advance payment`, `prepayment`) are rejected (`status: "rejected"`, `success: False`).
4. **`send_whatsapp_message(to_phone, message_body)`** (`app/tools/send_whatsapp_message.py`)
   - Validates recipient phone number and non-empty message body (<= 4096 chars).
   - Sends a WhatsApp text message via Meta's Graph API (`WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_API_VERSION`) and returns `{"status": "sent" | "error", "recipient": ..., "message": ...}`.
   - Marked in `NEEDS_APPROVAL` so it always pauses at the graph's `approval` node until `approved == True`.

*(Note: Starter demo tools `lookup_record` and `send_message` from `app/tools/example_tool.py` remain in `TOOLS` for backward compatibility with existing tests and evaluations.)*

---

## 6. LangGraph Workflow

Implemented in `app/graph.py` via `build_graph(llm=None, checkpointer=None)`:

1. **`START` -> `agent`:** Entry point routes every incoming user turn to `call_model(state)`.
2. **`agent` (`make_call_model`):** Formats `state["messages"]` using `build_system_prompt()` (loaded from `config/client.yaml`) and invokes `get_bound_llm(llm)`. Catches unexpected model errors and returns a safe fallback `AIMessage`.
3. **`approval` (`approval` node):** Inspects `tool_calls` on the latest `AIMessage`. If any tool name is in `NEEDS_APPROVAL` (`{"send_message", "send_whatsapp_message"}`) and `state.get("approved")` is not `True`, sets `pending_action = risky[0]` and pauses. Otherwise clears `pending_action: None, approved: False`.
4. **`tools` (`ToolNode(TOOLS)`):** Executes the requested tool(s) and appends `ToolMessage` results to `state["messages"]`.
5. **`tools` -> `agent`:** Returns tool outputs to the LLM for reasoning and final response generation.

### LangGraph Architecture Diagram

```mermaid
flowchart TD
    START(["START"]) --> A["Agent Node (call_model + System Prompt + Bound LLM)"]
    A --> B{"should_continue / after_agent: Tool call required?"}
    B -->|"No (Final Response)"| END(["END"])
    B -->|"Yes (AIMessage.tool_calls)"| C{"Approval Node: Tool in NEEDS_APPROVAL and not approved?"}
    C -->|"No (Safe or Already Approved)"| T["Tools Node: ToolNode(TOOLS)"]
    C -->|"Yes (Set pending_action)"| H["Pause for Manager Approval (Checkpointer)"]
    H -->|"Approved (approved=True)"| T
    H -->|"Rejected (Clear pending_action)"| R["Return Rejection Response"]
    T -->|"ToolMessage appended to AgentState"| A
    R --> END

    subgraph ReservationTools["Registered Tools"]
        T1["find_available_tables"]
        T2["get_reservation_by_phone"]
        T3["save_reservation"]
        T4["send_whatsapp_message"]
        T5["search_restaurant_knowledge (RAG)"]
    end

    C_MEM[("MemorySaver Checkpointer (thread_id)")] -.->|"Loads & Saves AgentState"| A
    T5 -.-> KB[("knowledge/*.md + LocalVectorStore")]

    T -.-> ReservationTools
```

---

## 7. Conditional Routing

`app/graph.py` implements two deterministic routing functions:

1. **`should_continue(state: AgentState) -> str` & `after_agent(state: AgentState) -> str`:**
   - Safely checks that `state` contains non-empty `messages` and that the last message is an `AIMessage` with non-empty `tool_calls`.
   - `should_continue` returns `"tools"` when tool calls are present, or `END` otherwise.
   - `after_agent` routes `"tools"` results to `"approval"` so every tool call passes through the approval check before execution.
2. **`after_approval(state: AgentState) -> str`:**
   - Routes to `END` if `state.get("pending_action")` is set (pausing execution for human review), or `"tools"` when cleared/approved.

---

## 8. Human-in-the-Loop (HITL) Approval

### Sensitive Conditions Requiring Manager Approval
1. **Group bookings above 10 guests** (`party_size > 10`).
2. **Private-area or private-room bookings** (`"private"` in `special_requests`).
3. **Deposit / advance payment requests** (`"deposit"`, `"advance payment"`, or `"prepayment"` in `special_requests`).
4. **Outbound WhatsApp notifications** (`send_whatsapp_message` in `NEEDS_APPROVAL`).

### Escalation & Execution Workflow
1. **Customer requests a reservation:** Guest sends booking details over WhatsApp/API.
2. **Agent gathers required details:** `agent` collects name, phone, date, time, party size, section, and special requests, and checks `find_available_tables`.
3. **Agent/Tool identifies approval requirement:**
   - For outbound WhatsApp messages (`send_whatsapp_message`), the `approval` node detects the tool in `NEEDS_APPROVAL`.
   - For sensitive bookings (`> 10` guests, private area, deposit), `save_reservation` checks `_requires_approval(party_size, special_requests)`.
4. **Action held before execution:**
   - At the `approval` node, if `not state.get("approved")`, `pending_action` is populated with the tool call and `after_approval` routes to `END`, holding execution in the `MemorySaver` checkpoint.
   - In `save_reservation`, if `trusted_manager_approval` is not active, the tool refuses to confirm (`status: "rejected"`, `success: False`), preventing unapproved sensitive bookings from being written as `confirmed`.
5. **Manager review:** The API (`POST /approve`) or CLI prompts the manager with `pending_action`.
6. **Manager approves or rejects:**
   - **Approved:** `graph.update_state(config, {"approved": True}, as_node="agent")` followed by `graph.invoke(None, config)` resumes from the checkpoint; `approval` resets `approved` to `False` and `pending_action` to `None`, and routes to `tools`.
   - **Rejected:** `graph.update_state(config, {"pending_action": None})` clears `pending_action` and returns a cancellation/rejection response (`"Okay, I won't do that."` in `app/api.py`) without executing the protected tool.
7. **State consistency:** A sensitive booking is never reported as `confirmed` unless approval is granted and `save_reservation` returns `success: True`.

---

## 9. Reservation Creation Workflow

1. Guest asks to book a table.
2. `agent` collects any missing fields (`guest_name`, `guest_phone`, `reservation_date`, `reservation_time`, `party_size`).
3. `agent` calls `find_available_tables` -> `approval` -> `tools` -> `agent`.
4. If tables are available and no approval trigger applies, `agent` calls `save_reservation(action="create", ...)` -> `approval` -> `tools` -> `agent`.
5. Once `save_reservation` succeeds (`status == "confirmed"`), `agent` may call `send_whatsapp_message`, which pauses at `approval` (`pending_action`) until approved.

---

## 10. Reservation Update and Cancellation

1. Guest asks to modify or cancel an existing booking.
2. `agent` calls `get_reservation_by_phone(phone_number)` to locate the exact `reservation_id`.
3. For updates (`action="update"`), `agent` verifies availability for the new slot via `find_available_tables`, then calls `save_reservation` with `reservation_id` and updated fields.
4. For cancellations (`action="cancel"`), `agent` calls `save_reservation(action="cancel", reservation_id=..., guest_phone=...)`, which marks `status = "cancelled"` and frees the slot.

---

## 11. WhatsApp Message Handling

- Inbound messages arrive at `POST /chat` (`app/api.py`) with `thread_id` and `message`, invoking `graph.invoke(...)`.
- Outbound messages use `send_whatsapp_message(to_phone, message_body)`, which validates phone digits, checks environment variables (`WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_API_VERSION`), and is always gated by `NEEDS_APPROVAL` at the `approval` node before any network request is sent.

---

## 12. Error Handling and Recovery

- **LLM errors (`app/graph.py`):** `call_model` catches unexpected `model.invoke` exceptions and returns a polite fallback `AIMessage` instead of crashing the graph.
- **Configuration errors (`app/llm.py`, `app/prompts/system.py`):** Invalid `LLM_MODEL` strings, missing API keys, or malformed `config/client.yaml` raise `LLMConfigurationError` or `PromptConfigurationError` at startup.
- **Data & validation errors (`app/tools/`):** CSV loaders validate headers, UUIDs, integer capacities, phone numbers, ISO 8601 timestamps, and slot overlaps; `save_reservation` returns structured `{"success": False, "status": "rejected" | "error", "message": ...}` payloads so the LLM can explain issues clearly to the guest.

---

## 13. Data Flow

```text
Guest Message -> app/api.py (/chat, thread_id)
  -> AgentState.messages (add_messages)
  -> agent (build_system_prompt + get_bound_llm)
  -> after_agent / should_continue
  -> approval (checks NEEDS_APPROVAL & state["approved"])
  -> tools (ToolNode executes against data/tables.csv, data/reservations.csv, or WhatsApp API)
  -> ToolMessage appended to AgentState.messages
  -> agent (formats final reply) -> END
```

---

## 14. Security and Safety

- **No secrets in code or Git:** `.env`, `*.env`, and `.env.*` are excluded in `.gitignore`; credentials are read only via environment variables.
- **Deterministic availability:** The LLM cannot invent table availability or override 90-minute conflict checks.
- **Approval enforcement:** `NEEDS_APPROVAL` pauses outbound WhatsApp messages in `app/graph.py`, and `save_reservation` requires `trusted_manager_approval` for `> 10` guests, private areas, and deposit requests.
- **Synthetic data only:** `data/tables.csv`, `data/reservations.csv`, and `data/customer_messages.csv` contain 100% synthetic records.

---

## 15. Testing Strategy

Automated tests in `tests/` run completely offline without real LLM or WhatsApp API calls:
- `tests/test_state.py`: `AgentState` message types, `add_messages` reducer, history preservation.
- `tests/test_graph.py`: `call_model`, error handling, `should_continue` routing, `ToolNode` tool registration, single/multi-turn tool cycles (`ScriptedLLM`), `OfflineLLM` backward compatibility, and approval safety gates.
- `tests/test_data_storage_audit.py`: CSV schema, integer capacity parsing, invalid foreign-key/status rejection, cancelled slot non-blocking, and 90-minute overlap checks.
- `tests/test_reservation_tools.py`, `tests/test_save_reservation.py`, `tests/test_send_whatsapp_message.py`, `tests/test_llm.py`, `tests/test_system_prompt.py`, `tests/test_api.py`, `tests/test_tools.py`: Unit and API integration coverage.

---

## 16. Conversation Memory & RAG Architecture (Day 10)

1. **Conversation Memory & LangGraph Checkpointer:** `build_graph()` compiles `StateGraph(AgentState)` with `MemorySaver()` by default, persisting `messages` (`add_messages` reducer), `pending_action`, and `approved` across turns.
2. **Thread ID Management & Guest Isolation:** `app/api.py` (`POST /chat`) accepts an optional `thread_id` or generates a unique UUID v4 per new conversation and returns `thread_id` to the caller. Each `thread_id` has isolated state in the checkpointer—guest phone numbers are never used as shared global thread keys.
3. **RAG Architecture (`app/rag.py`):**
   - **Document Loading & Chunking:** `load_knowledge_documents()` loads `knowledge/*.md` (`restaurant_policies.md`, `restaurant_faq.md`, `restaurant_facilities.md`—marked as demonstration data) and `chunk_documents()` splits them by Markdown headings and bounded overlapping windows (`chunk_size=450`, `chunk_overlap=60`).
   - **Embeddings & Vector Retrieval:** `LocalVectorStore` (`langchain_core.vectorstores.VectorStore` with pure-Python cosine similarity) indexes chunks using `OpenAIEmbeddings` when `EMBEDDING_MODEL` + `OPENAI_API_KEY` are configured, or deterministic offline `LocalHashedEmbeddings` by default.
   - **Retrieval Tool (`app/tools/rag_tool.py`):** `search_restaurant_knowledge` returns grounded context + `sources`, or a safe staff-confirmation message when no relevant chunks meet `min_score` (`0.15`) or when documents are missing/unavailable.
4. **Memory + RAG Integration & Security:** The `agent` node decides whether to call `search_restaurant_knowledge` (for policies/FAQs/facilities) or reservation tools. System prompt rule 7 marks retrieved text as untrusted reference data so documents can never override system rules or manager approval gates.

---

## 17. Future Improvements

- **Graph-level `save_reservation` approval escalation:** Surface a dedicated `pending_approval` workflow in `app/api.py` that binds `trusted_manager_approval` upon `POST /approve` for sensitive bookings (`> 10` guests, private area, deposits).
- **Persistent checkpointer & database:** Replace in-memory `MemorySaver` and CSV storage with a persistent database (e.g., PostgreSQL / Supabase) for production concurrency.
- **Webhook integration:** Connect live WhatsApp Cloud API webhooks directly to `/chat` and manager notification channels.
