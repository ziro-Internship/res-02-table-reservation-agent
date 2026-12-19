# Data Schema & Synthetic Data Design (Day 3)

> Data architecture and synthetic dataset specification for the **WhatsApp-First Table Reservation Agent** (`res-02-table-reservation-agent`), built in the **Ziro.digital 20-Day Agent Internship**.
> **Privacy Notice:** All records, names, phone numbers, and timestamps in this document are 100% synthetic. No real customer data is used.

---

## 1. Introduction

### Purpose of the Data Schema
This document defines the structured data model, operational rules, approval constraints, and validation logic for the Table Reservation Agent. It serves as the single source of truth for future synthetic data generation (Day 4) and backend tool implementation (Days 6–7).

### Why Structured Restaurant Data Is Essential
A restaurant reservation system must track exact table capacities, physical sections, active/inactive statuses, and time-bound bookings. Without a well-defined schema, reservations cannot be reliably queried, updated, or audited, leading to the same double-bookings and lost details described in `PROBLEM.md`.

### Why the LLM Must Not Independently Calculate Availability or Conflicts
Large Language Models (LLMs) are probabilistic text generators—not deterministic databases or scheduling engines. The LLM **must never** mentally compute whether a table is free, estimate capacity fit, or decide whether two time slots overlap. All availability checks, conflict detection, and state transitions must be performed deterministically by backend Python tools reading and writing structured data.

### How Future Backend Tools Will Use This Schema
Future LangGraph tools will query the `tables` entity to filter active tables meeting party-size and section requirements, cross-reference `reservations` to detect overlapping `confirmed` bookings, and enforce human-in-the-loop approval gates before finalizing sensitive requests.

---

## 2. Physical Tables Entity (`tables`)

Represents the physical seating inventory of the restaurant.

### Schema Definition

| Field | Data Type | Constraints | Description |
|---|---|---|---|
| `table_id` | `VARCHAR(16)` | **Primary Key**, NOT NULL, Unique | Unique table identifier (e.g., `T1`, `T2`) |
| `capacity` | `INTEGER` | NOT NULL, `>= 1` | Maximum number of guests the table can seat |
| `section` | `VARCHAR(32)` | NOT NULL, Enum | Restaurant seating section: `indoor`, `outdoor`, `AC`, `family` |
| `is_active` | `BOOLEAN` | NOT NULL, Default `true` | Whether the table is currently available for service |

### Constraints & Validation Rules
- **Primary Key:** `table_id` uniquely identifies each physical table.
- **Allowed `section` values:** Must be one of `indoor`, `outdoor`, `AC`, or `family`.
- **Capacity rule:** `capacity` must be a positive integer (`>= 1`).
- **Serviceability rule:** Only tables with `is_active = true` may be assigned to new or modified reservations.

### Example Synthetic Table Records (12 Tables)

| table_id | capacity | section | is_active |
|---|---|---|---|
| `T1` | 2 | `indoor` | `true` |
| `T2` | 2 | `AC` | `true` |
| `T3` | 4 | `indoor` | `true` |
| `T4` | 4 | `AC` | `true` |
| `T5` | 4 | `outdoor` | `true` |
| `T6` | 6 | `family` | `true` |
| `T7` | 6 | `AC` | `true` |
| `T8` | 8 | `family` | `true` |
| `T9` | 10 | `indoor` | `true` |
| `T10` | 12 | `family` | `true` |
| `T11` | 14 | `AC` | `true` |
| `T12` | 6 | `outdoor` | `false` |

*(Note: `T12` is marked `is_active = false` to represent an out-of-service or maintenance table that tools must exclude.)*

---

## 3. Reservations Entity (`reservations`)

Represents individual customer table bookings and their lifecycle states.

### Schema Definition

| Field | Data Type | Requirement | Description |
|---|---|---|---|
| `reservation_id` | `UUID` | **Mandatory** (PK, Unique) | Unique reservation identifier (UUID v4) |
| `guest_name` | `VARCHAR(120)` | **Mandatory** | Synthetic customer name |
| `guest_phone` | `VARCHAR(24)` | **Mandatory** | Synthetic WhatsApp/phone number (e.g., `+1-555-0101`) |
| `party_size` | `INTEGER` | **Mandatory** (`>= 1`) | Number of guests in the booking |
| `booking_time` | `TIMESTAMP WITH TIME ZONE` | **Mandatory** (ISO 8601) | Reservation date and time with timezone offset |
| `table_id` | `VARCHAR(16)` | **Mandatory** (FK) | Foreign key referencing `tables.table_id` |
| `status` | `VARCHAR(32)` | **Mandatory** (Enum) | Current status: `confirmed`, `cancelled`, `pending_approval` |
| `created_at` | `TIMESTAMP WITH TIME ZONE` | **Mandatory** (ISO 8601) | Timestamp when the record was created |
| `updated_at` | `TIMESTAMP WITH TIME ZONE` | **Mandatory** (ISO 8601) | Timestamp of the most recent update |
| `special_requests` | `TEXT` | Optional (Nullable) | Notes such as high chair, private area, or deposit details |
| `approval_required` | `BOOLEAN` | **Mandatory** (Default `false`) | `true` if any manager approval rule was triggered |
| `approved_by` | `VARCHAR(64)` | Optional (Nullable) | Identifier of the manager who approved the booking |
| `approved_at` | `TIMESTAMP WITH TIME ZONE` | Optional (Nullable) | Timestamp when manager approval was granted |

### Allowed `status` Values
- `confirmed`: Table is actively reserved for the guest.
- `pending_approval`: Booking requires manager review before it can be finalized.
- `cancelled`: Booking was cancelled by the guest or rejected/cancelled by the manager.

### Example Synthetic Reservation Records (12 Reservations)

| reservation_id | guest_name | guest_phone | party_size | booking_time | table_id | status | approval_required | special_requests |
|---|---|---|---|---|---|---|---|---|
| `11111111-1111-4111-8111-111111111101` | Aarav Mehta | `+1-555-0101` | 2 | `2026-12-20T12:30:00+05:30` | `T1` | `confirmed` | `false` | `null` |
| `11111111-1111-4111-8111-111111111102` | Priya Sharma | `+1-555-0102` | 4 | `2026-12-20T13:00:00+05:30` | `T4` | `confirmed` | `false` | `Window seat preferred` |
| `11111111-1111-4111-8111-111111111103` | Rohan Verma | `+1-555-0103` | 6 | `2026-12-20T19:00:00+05:30` | `T6` | `confirmed` | `false` | `High chair needed` |
| `11111111-1111-4111-8111-111111111104` | Sneha Nair | `+1-555-0104` | 4 | `2026-12-20T19:30:00+05:30` | `T5` | `cancelled` | `false` | `Guest rescheduled plans` |
| `11111111-1111-4111-8111-111111111105` | Vikram Reddy | `+1-555-0105` | 2 | `2026-12-20T20:00:00+05:30` | `T1` | `confirmed` | `false` | `null` |
| `11111111-1111-4111-8111-111111111106` | Ananya Iyer | `+1-555-0106` | 12 | `2026-12-20T20:00:00+05:30` | `T10` | `pending_approval` | `true` | `Large group above 10 guests` |
| `11111111-1111-4111-8111-111111111107` | Karan Kapoor | `+1-555-0107` | 8 | `2026-12-20T20:30:00+05:30` | `T8` | `pending_approval` | `true` | `Private dining area requested` |
| `11111111-1111-4111-8111-111111111108` | Meera Joshi | `+1-555-0108` | 10 | `2026-12-21T13:00:00+05:30` | `T9` | `pending_approval` | `true` | `Birthday setup; deposit requested` |
| `11111111-1111-4111-8111-111111111109` | Siddharth Rao | `+1-555-0109` | 4 | `2026-12-21T13:30:00+05:30` | `T3` | `confirmed` | `false` | `null` |
| `11111111-1111-4111-8111-111111111110` | Neha Gupta | `+1-555-0110` | 2 | `2026-12-21T19:00:00+05:30` | `T2` | `confirmed` | `false` | `Anniversary dessert note` |
| `11111111-1111-4111-8111-111111111111` | Arjun Kulkarni | `+1-555-0111` | 6 | `2026-12-21T19:30:00+05:30` | `T7` | `confirmed` | `false` | `null` |
| `11111111-1111-4111-8111-111111111112` | Divya Menon | `+1-555-0112` | 14 | `2026-12-21T20:00:00+05:30` | `T11` | `confirmed` | `true` | `Approved by Manager_01 at 2026-12-19T18:15:00+05:30` |

---

## 4. Restaurant Operating Rules & Configuration

To avoid inventing unverified business rules, the configuration below separates **established project requirements** (from `README.md`, `PROBLEM.md`, and `config/client.yaml`) from **proposed synthetic defaults** used for testing and dataset generation.

### Established Project Requirements
- **Maximum party size for automatic confirmation:** Up to **10 guests**.
- **Group reservations above 10 guests:** Require mandatory manager approval (`pending_approval`).
- **Private-area bookings:** Require mandatory manager approval (`pending_approval`).
- **Deposit requests:** Any reservation involving a deposit request requires mandatory manager approval (`pending_approval`).
- **Timezone (from `config/client.yaml`):** `Asia/Kolkata` (`+05:30`).
- **Reservation time format:** ISO 8601 with timezone offset (e.g., `2026-12-20T19:00:00+05:30`).
- **Table capacity restriction:** `party_size` must not exceed the assigned table's `capacity`.
- **Inactive table restriction:** Tables with `is_active = false` cannot be assigned.
- **No overlapping confirmed bookings:** A table cannot have two `confirmed` reservations whose time slots overlap.

### Proposed Synthetic Defaults (For Prototype & Testing)
- **Restaurant opening time (proposed synthetic default):** `11:00` (`Asia/Kolkata`).
- **Restaurant closing time (proposed synthetic default):** `23:00` (`Asia/Kolkata`), with last booking at `21:30`.
- **Operating days (proposed synthetic default):** Monday through Sunday (7 days a week).
- **Standard reservation slot duration (proposed synthetic default):** `90 minutes` (used to calculate slot overlap windows).
- **Cancellation rules (proposed synthetic default):** Guests may cancel a `confirmed` or `pending_approval` reservation at any time prior to `booking_time`; status becomes `cancelled` and the table slot is released.
- **Booking modification rules (proposed synthetic default):** Guests may request changes to `booking_time` or `party_size`. Modifications must re-run capacity, active-table, overlap, and approval checks. If a modification triggers an approval condition (e.g., party size increases above 10), status must transition to `pending_approval`.

---

## 5. Human-in-the-Loop Approval Rules

### Mandatory `pending_approval` Triggers
A reservation **must** enter `pending_approval` (with `approval_required = true`) whenever any of the following conditions apply:
1. **Group reservations above 10 people** (`party_size > 10`).
2. **Private-area bookings** (guest requests a private dining room or private area).
3. **Any reservation involving a deposit request** (advance payment or deposit required/requested).

### Why Manager Approval Is Required
- **Capacity & floor logistics:** Groups above 10 or private-area events may require table merging, dedicated staff, or special seating arrangements.
- **Financial & policy control:** Deposit requests involve payment terms that must be verified by a human manager.

### How `pending_approval` Differs from `confirmed`
- `pending_approval` records represent a **hold/request awaiting manager review**—not a finalized booking.
- Customers must be informed that their request is awaiting manager confirmation rather than promising a confirmed table.
- Availability checks should treat `confirmed` bookings as occupied slots; `pending_approval` requests are reviewed by the manager before locking the slot as `confirmed`.

### Status Transitions on Manager Decision
- **If approved:** `status` changes from `pending_approval` to `confirmed`, and `approved_by`, `approved_at`, and `updated_at` are populated.
- **If rejected or declined:** `status` changes from `pending_approval` to `cancelled` (with the reason noted in `special_requests` and `updated_at` refreshed). No unsupported status (such as `rejected`) is invented.

### Why the LLM Must Never Bypass Approval
The LangGraph workflow enforces approval in code (`NEEDS_APPROVAL` / `approval` node in `DESIGN.md`). Even if a guest insists or uses urgent language, the LLM cannot mark `approved = True` or finalize a `pending_approval` booking without explicit manager action.

---

## 6. Relationships and Data Integrity

### Core Integrity Rules
- **One-to-Many Relationship:** One physical table (`tables`) can host multiple reservations (`reservations`) across non-overlapping time slots.
- **Valid Foreign Key:** Every reservation's `table_id` must reference an existing `tables.table_id`.
- **Active Table Requirement:** A table must have `is_active = true` before it can be assigned to a reservation.
- **Capacity Enforcement:** `reservations.party_size <= tables.capacity` for the assigned `table_id`.
- **No Overlapping Confirmed Reservations:** For any given `table_id`, no two `confirmed` reservations may overlap within the configured slot duration (90 minutes proposed default).
- **Pending Bookings Not Treated as Confirmed:** `pending_approval` reservations must remain distinct from `confirmed` bookings until approved.

### Entity-Relationship Diagram

```mermaid
erDiagram
    TABLES ||--o{ RESERVATIONS : "hosts"
    TABLES {
        varchar table_id PK
        integer capacity
        varchar section
        boolean is_active
    }
    RESERVATIONS {
        uuid reservation_id PK
        varchar guest_name
        varchar guest_phone
        integer party_size
        timestamptz booking_time
        varchar table_id FK
        varchar status
        timestamptz created_at
        timestamptz updated_at
        text special_requests
        boolean approval_required
        varchar approved_by
        timestamptz approved_at
    }
```

---

## 7. Synthetic Dataset Examples

The 12 tables in Section 2 and 12 reservations in Section 3 form a complete, conflict-free synthetic dataset:
- **Unique Table IDs:** `T1` through `T12` (11 active, 1 inactive).
- **Unique Reservation UUIDs:** `11111111-1111-4111-8111-111111111101` through `...1112`.
- **Valid Foreign Keys:** All reservations reference active tables (`T1`–`T11`); none reference inactive `T12`.
- **Capacity Fit:** Every reservation's `party_size` is less than or equal to its assigned table's `capacity`.
- **Fake Phone Numbers:** All numbers use the reserved synthetic range `+1-555-0101` through `+1-555-0112`.
- **Status Coverage:** Includes `confirmed` (8), `pending_approval` (3), and `cancelled` (1).
- **Zero Confirmed Overlaps:** `T1` has two `confirmed` bookings on `2026-12-20` (`12:30` and `20:00`), separated by 7.5 hours.

### Sample JSON Representation (Reservation Record)

```json
{
  "reservation_id": "11111111-1111-4111-8111-111111111106",
  "guest_name": "Ananya Iyer",
  "guest_phone": "+1-555-0106",
  "party_size": 12,
  "booking_time": "2026-12-20T20:00:00+05:30",
  "table_id": "T10",
  "status": "pending_approval",
  "created_at": "2026-12-19T14:10:00+05:30",
  "updated_at": "2026-12-19T14:10:00+05:30",
  "special_requests": "Large group above 10 guests",
  "approval_required": true,
  "approved_by": null,
  "approved_at": null
}
```

---

## 8. Future Tool Integration (Planned Only)

The following planned backend tools will interact with this schema in later milestones (documented here for design alignment only—not yet implemented):

| Planned Tool | Schema Entities Used | Required Inputs & Behavior |
|---|---|---|
| `check_table_availability` | `tables`, `reservations` | Reads `booking_time`, `party_size`, optional `section`. Filters `tables` where `is_active = true` and `capacity >= party_size`, then excludes tables with overlapping `confirmed` reservations. |
| `create_reservation` | `tables`, `reservations` | Validates fields, checks availability, evaluates approval rules (`party_size > 10`, private area, deposit), and inserts a `confirmed` or `pending_approval` record with a new UUID. |
| `modify_reservation` | `tables`, `reservations` | Looks up `reservation_id`, validates new `booking_time` or `party_size`, re-checks table capacity/conflicts, and sets `pending_approval` if an approval trigger is met. |
| `cancel_reservation` | `reservations` | Looks up `reservation_id` (and optionally `guest_phone`), updates `status` to `cancelled`, and refreshes `updated_at`. |
| `request_manager_approval` | `reservations` | Submits a `pending_approval` reservation summary (`reservation_id`, `guest_name`, `party_size`, `booking_time`, `special_requests`) to the manager approval gate. |
| `send_reservation_confirmation` | `reservations`, `tables` | Reads `guest_name`, `guest_phone`, `booking_time`, `party_size`, `table_id`, and `status` (`confirmed` only) to format and send a WhatsApp confirmation. |
| `send_reservation_reminder` | `reservations` | Queries upcoming `confirmed` reservations and uses `guest_name`, `guest_phone`, `booking_time`, and `party_size` to send a timely WhatsApp reminder. |

---

## 9. Data Validation and Safety

All future backend tools must enforce the following validation and safety checks:

1. **Required-Field Validation:** Reject records missing `reservation_id`, `guest_name`, `guest_phone`, `party_size`, `booking_time`, `table_id`, `status`, `created_at`, `updated_at`, or `approval_required`.
2. **UUID Validation:** Verify `reservation_id` conforms to standard UUID format.
3. **Phone-Number Format Validation:** Validate `guest_phone` against E.164 or standard international format (e.g., `^\+[1-9]\d{0,2}[-\s]?\d{3,14}$` for synthetic formats like `+1-555-0101`).
4. **Party-Size Validation:** Ensure `party_size` is a positive integer (`>= 1`).
5. **Table-Capacity Validation:** Enforce `party_size <= tables.capacity` and `tables.is_active == true`.
6. **Booking-Time Validation:** Require valid ISO 8601 timestamps with timezone offset, within operating hours.
7. **Reservation-Status Validation:** Restrict `status` strictly to `confirmed`, `cancelled`, or `pending_approval`.
8. **Foreign-Key Validation:** Confirm `table_id` exists in `tables`.
9. **Duplicate-Booking Prevention:** Block any `confirmed` insert or update if the same `table_id` already has a `confirmed` reservation within the 90-minute slot window.
10. **Synthetic Data Privacy:** Never store or commit real guest names, real phone numbers, or production customer records in the repository.

---

## 10. Day 3 Completion Summary

- **What was designed:** A complete relational data schema (`tables` and `reservations`) with operating rules, human-in-the-loop approval logic, integrity constraints, validation rules, and planned tool contracts.
- **Entities defined:** `tables` (4 fields, 12 synthetic records) and `reservations` (13 fields, 12 synthetic records).
- **Operational rules documented:** Separated established requirements (`party_size > 10`, private-area, and deposit approval rules; `Asia/Kolkata` timezone; capacity/active/no-overlap constraints) from proposed synthetic defaults (11:00–23:00 hours, 90-minute slots, modification/cancellation defaults).
- **How it supports future agent development:** Gives Day 4 (`scripts/generate_data.py` & `DATA_CARD.md`) an exact target schema and gives Days 6–11 (tools and LangGraph workflow) deterministic constraints so the LLM never guesses availability or bypasses manager approvals.
- **Next development stage:** Day 4 — updating `scripts/generate_data.py` to generate synthetic `tables` and `reservations` datasets matching this schema and documenting them in `DATA_CARD.md`.
