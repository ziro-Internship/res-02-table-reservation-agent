# Data Card — Table Reservation Agent (Day 4)

## 1. Dataset Overview

- **Project Name:** Table Reservation Agent (`res-02-table-reservation-agent`, Ziro.digital 20-Day Agent Internship)
- **Purpose:** Provide realistic, reproducible, and schema-compliant synthetic restaurant data for testing availability checks, reservation creation/modification/cancellation, ambiguous WhatsApp queries, and human-in-the-loop manager approval workflows.
- **Generation Method:** Generated deterministically by `generate_synthetic_data.py` in accordance with `DATA_SCHEMA.md`.
- **Faker & LLM-Assisted Approach:** Structured restaurant tables and reservation records are generated using Python's `Faker` (`en_IN` locale, fixed seed `42`). Customer WhatsApp messages support optional LLM-assisted generation when `LLM_MODEL` is configured in `.env`, with a deterministic local template fallback when offline. **For the current dataset, the local template fallback (`local_template_fallback`) was used** because no external `LLM_MODEL` API key is configured.

---

## 2. Dataset Files

All generated datasets live in `data/`:

1. **`data/tables.csv`**
   - Physical restaurant seating inventory.
   - Columns: `table_id`, `capacity`, `section`, `is_active`.
2. **`data/reservations.csv`**
   - Synthetic table booking records across a 30-day window (`2026-12-20` to `2027-01-18`, `Asia/Kolkata` `+05:30`).
   - Columns: `reservation_id`, `guest_name`, `guest_phone`, `party_size`, `booking_time`, `table_id`, `status`, `created_at`, `updated_at`, `special_requests`, `approval_required`, `approved_by`, `approved_at`.
3. **`data/customer_messages.csv`**
   - Conversational WhatsApp-style guest messages covering bookings, availability checks, modifications, cancellations, ambiguous requests, and manager-approval scenarios.
   - Columns: `message_id`, `reservation_id` (nullable for new inquiries), `guest_phone`, `message_text`, `intent`, `requires_clarification`, `approval_required`.

---

## 3. Dataset Statistics

All counts below are measured directly from the generated CSV files (`--seed 42`):

- **Total table records:** `50` (`45` active, `5` inactive)
- **Total reservation records:** `200`
- **Total customer messages:** `200` (`49` approval-required, `34` requiring clarification)
- **Approval-required reservation scenarios:** `60` (covering groups `> 10` guests, private dining area requests, and deposit requests)

### Reservation Status Distribution
| Status | Count |
|---|---|
| `confirmed` | 117 |
| `pending_approval` | 53 |
| `cancelled` | 30 |

### Restaurant Section Distribution (`tables.csv`)
| Section | Count |
|---|---|
| `AC` | 14 |
| `indoor` | 13 |
| `outdoor` | 13 |
| `family` | 10 |

### Party-Size Distribution (`reservations.csv`)
| Party Size | Count |
|---|---|
| 2 | 34 |
| 3 | 11 |
| 4 | 30 |
| 5 | 19 |
| 6 | 21 |
| 8 | 25 |
| 10 | 35 |
| 11 | 5 |
| 12 | 11 |
| 14 | 3 |
| 16 | 6 |

### Customer Message Intent Distribution (`customer_messages.csv`)
| Intent | Count |
|---|---|
| `book_table` | 94 |
| `check_availability` | 34 |
| `ambiguous_request` | 34 |
| `modify_reservation` | 33 |
| `cancel_reservation` | 5 |

---

## 4. Synthetic Data Generation

- **Faker Integration:** `Faker("en_IN")` with `Faker.seed(42)` and `random.Random(42)` produces realistic Indian guest names, deterministic UUID v4 reservation IDs, and varied booking timestamps in ISO 8601 format (`+05:30`). Guest phone numbers are drawn from a pool of 80 synthetic numbers in the reserved fictional `+1-555-0100` to `+1-555-0179` range.
- **Customer Message Generation:** `generate_customer_messages()` checks `LLM_MODEL` from `.env`. When unconfigured (as in this offline run), it uses `local_template_fallback` to produce varied, natural WhatsApp requests linked consistently to `reservations.csv` (as well as unlinked availability checks and ambiguous requests).

---

## 5. Data Privacy

- All names, phone numbers, reservation IDs, and message texts are 100% synthetic.
- No real customer data, personal phone numbers, or production restaurant records are stored or committed.

---

## 6. Data Quality and Validation

`generate_synthetic_data.py` runs `validate_datasets()` before writing any CSV files and raises an explicit error if any rule fails. All **13/13** validation checks passed:

1. Unique `table_id` values (`50/50`).
2. Unique, valid UUID v4 `reservation_id` values (`200/200`).
3. Every `reservations.table_id` references an existing `tables.table_id`.
4. All `guest_phone` values match the synthetic `+1-555-01XX` pattern.
5. All `party_size` values are positive integers.
6. Every reservation satisfies `party_size <= tables.capacity`.
7. Zero `confirmed` reservations are assigned to inactive tables (`is_active = false`).
8. All `booking_time` values parse as valid ISO 8601 timestamps.
9. All `status` values belong to `confirmed`, `cancelled`, or `pending_approval`.
10. Zero overlapping `confirmed` reservations occur on the same table within the 90-minute slot window.
11. Zero `approval_required = true` reservations are auto-confirmed (`confirmed` without `approved_by`).
12. All groups `> 10`, private-area requests, and deposit requests set `approval_required = true`.
13. All non-empty `customer_messages.reservation_id` values reference valid reservations.

---

## 7. Limitations

- Synthetic records are test data and do not capture every real-world dining scenario (such as multi-table combining, walk-in seating, or seasonal menu notes).
- Customer messages in the current generated dataset were created by the deterministic `local_template_fallback` rather than a live LLM, so phrasing diversity reflects template patterns.

---

## 8. Reproducibility

To reproduce the exact datasets on Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python generate_synthetic_data.py
```

By default, the script uses `--seed 42`, `--tables 50`, `--reservations 200`, and `--messages 200`. You can also customize counts or seed via CLI flags (e.g., `python generate_synthetic_data.py --seed 42 --tables 50 --reservations 200`).
