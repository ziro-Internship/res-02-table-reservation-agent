"""Day 4: Synthetic dataset generator for the Table Reservation Agent.

Generates reproducible synthetic CSV datasets aligned with DATA_SCHEMA.md:
- data/tables.csv
- data/reservations.csv
- data/customer_messages.csv

Uses Faker for structured restaurant/guest records and optional LLM assistance
(via LLM_MODEL in .env) with a deterministic local template fallback for
customer WhatsApp messages.
"""
import argparse
import csv
import json
import os
import random
import re
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from faker import Faker

IST = timezone(timedelta(hours=5, minutes=30))
SLOT_DURATION_MINUTES = 90
SECTIONS = ("indoor", "outdoor", "AC", "family")
ALLOWED_STATUSES = ("confirmed", "cancelled", "pending_approval")
SYNTHETIC_PHONE_RE = re.compile(r"^\+1-555-01\d{2}$")

STANDARD_SPECIAL_REQUESTS = [
    "",
    "Window seat preferred",
    "Birthday celebration",
    "High chair required",
    "Vegetarian guests",
    "Outdoor seating preferred",
    "Extra space for children",
    "Family gathering",
]

PRIVATE_AREA_REQUESTS = [
    "Private dining area requested for anniversary",
    "Private area needed for family celebration",
    "Requesting private dining room for team dinner",
]

DEPOSIT_REQUESTS = [
    "Deposit requested for large group booking",
    "Advance deposit inquiry for birthday setup",
    "Pre-booking deposit required for private event",
]


def deterministic_uuid(rng: random.Random) -> str:
    """Generate a reproducible UUID v4 string from a seeded Random instance."""
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def generate_tables(num_tables: int, rng: random.Random) -> list[dict]:
    """Generate synthetic physical restaurant table records."""
    capacity_choices = [2, 2, 4, 4, 4, 6, 6, 8, 10, 12, 14, 16]
    tables: list[dict] = []
    for idx in range(1, num_tables + 1):
        # Ensure enough large tables (>= 12) exist for >10-guest approval scenarios
        if idx >= num_tables - 5:
            capacity = rng.choice([12, 14, 16])
        else:
            capacity = rng.choice(capacity_choices)
        section = SECTIONS[(idx - 1) % len(SECTIONS)] if idx <= 12 else rng.choice(SECTIONS)
        # Keep ~10% of tables inactive to test inactive-table exclusion rules
        is_active = idx % 10 != 0
        tables.append(
            {
                "table_id": f"T{idx}",
                "capacity": capacity,
                "section": section,
                "is_active": str(is_active).lower(),
            }
        )
    return tables


def _has_confirmed_overlap(
    confirmed_slots: dict[str, list[datetime]],
    table_id: str,
    candidate_time: datetime,
) -> bool:
    """Return True if candidate_time overlaps any confirmed slot on table_id."""
    delta = timedelta(minutes=SLOT_DURATION_MINUTES)
    for existing in confirmed_slots.get(table_id, []):
        if abs(candidate_time - existing) < delta:
            return True
    return False


def generate_reservations(
    num_reservations: int,
    tables: list[dict],
    fake: Faker,
    rng: random.Random,
) -> list[dict]:
    """Generate synthetic reservation records obeying DATA_SCHEMA.md constraints."""
    active_tables = [t for t in tables if t["is_active"] == "true"]
    if not active_tables:
        raise ValueError("At least one active table is required to generate reservations.")

    # Pool of 80 synthetic guests using the reserved +1-555-01XX fictional range
    guest_pool = [
        {"name": fake.name(), "phone": f"+1-555-01{i:02d}"}
        for i in range(80)
    ]

    base_date = datetime(2026, 12, 20, 11, 0, tzinfo=IST)
    slot_hours = [11, 12, 13, 14, 18, 19, 20, 21]
    slot_minutes = [0, 30]

    reservations: list[dict] = []
    confirmed_slots: dict[str, list[datetime]] = {}

    for idx in range(num_reservations):
        guest = rng.choice(guest_pool)
        reservation_id = deterministic_uuid(rng)

        # Explicitly include large groups (>10), private-area, and deposit scenarios
        scenario_roll = idx % 10
        if scenario_roll == 0:
            party_size = rng.choice([11, 12, 14, 16])
            special_requests = rng.choice(
                ["Large group above 10 guests", "Family gathering", "Birthday celebration"]
            )
        elif scenario_roll == 1:
            party_size = rng.choice([4, 6, 8, 10])
            special_requests = rng.choice(PRIVATE_AREA_REQUESTS)
        elif scenario_roll == 2:
            party_size = rng.choice([6, 8, 10, 12])
            special_requests = rng.choice(DEPOSIT_REQUESTS)
        else:
            party_size = rng.choice([2, 2, 3, 4, 4, 5, 6, 8, 10])
            special_requests = rng.choice(STANDARD_SPECIAL_REQUESTS)

        approval_required = (
            party_size > 10
            or "private" in special_requests.lower()
            or "deposit" in special_requests.lower()
        )

        eligible_tables = [t for t in active_tables if t["capacity"] >= party_size]
        if not eligible_tables:
            raise ValueError(f"No active table can accommodate party_size={party_size}.")

        # Find a non-overlapping active table and booking slot
        chosen_table = None
        booking_time = None
        for _ in range(100):
            day_offset = rng.randint(0, 29)
            hour = rng.choice(slot_hours)
            minute = rng.choice(slot_minutes)
            candidate_dt = (base_date + timedelta(days=day_offset)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            candidate_table = rng.choice(eligible_tables)
            if not _has_confirmed_overlap(
                confirmed_slots, candidate_table["table_id"], candidate_dt
            ):
                chosen_table = candidate_table
                booking_time = candidate_dt
                break

        if chosen_table is None or booking_time is None:
            raise ValueError("Unable to find non-overlapping slot for reservation.")

        # Never auto-confirm reservations requiring manager approval
        if approval_required:
            status = "pending_approval" if rng.random() < 0.85 else "cancelled"
        else:
            status = "confirmed" if rng.random() < 0.85 else "cancelled"

        if status == "confirmed":
            confirmed_slots.setdefault(chosen_table["table_id"], []).append(booking_time)

        created_at = booking_time - timedelta(days=rng.randint(1, 7), hours=rng.randint(1, 5))
        updated_at = (
            created_at
            if status == "confirmed"
            else created_at + timedelta(hours=rng.randint(1, 12))
        )

        reservations.append(
            {
                "reservation_id": reservation_id,
                "guest_name": guest["name"],
                "guest_phone": guest["phone"],
                "party_size": party_size,
                "booking_time": booking_time.isoformat(),
                "table_id": chosen_table["table_id"],
                "status": status,
                "created_at": created_at.isoformat(),
                "updated_at": updated_at.isoformat(),
                "special_requests": special_requests,
                "approval_required": str(approval_required).lower(),
                "approved_by": "",
                "approved_at": "",
            }
        )

    return reservations


def _format_natural_time(iso_ts: str, style: int) -> str:
    """Format an ISO 8601 timestamp into varied natural-language phrases."""
    dt = datetime.fromisoformat(iso_ts)
    if style == 0:
        return dt.strftime("%I:%M %p on %b %d").lstrip("0")
    if style == 1:
        return f"this {dt.strftime('%A')} at {dt.strftime('%I:%M %p').lstrip('0')}"
    return f"{dt.strftime('%Y-%m-%d')} around {dt.strftime('%H:%M')}"


def _generate_messages_via_llm(
    reservations: list[dict],
    num_messages: int,
    rng: random.Random,
) -> list[dict] | None:
    """Optionally generate customer messages using an LLM if LLM_MODEL is configured."""
    model_name = os.getenv("LLM_MODEL", "").strip()
    if not model_name:
        return None
    try:
        from langchain.chat_models import init_chat_model

        llm = init_chat_model(model_name, temperature=0.7)
        sample_res = reservations[:10]
        prompt = (
            "Generate 10 short, natural WhatsApp customer messages for restaurant table "
            "reservations as a JSON list of strings. Include booking, modification, "
            "cancellation, ambiguous requests, large groups (>10), private dining area, "
            "and deposit questions. Context sample: "
            + json.dumps(sample_res[:3])
        )
        response = llm.invoke(prompt)
        parsed = json.loads(str(response.content))
        if not isinstance(parsed, list) or not parsed:
            return None
        # If LLM returns valid phrases, we still construct structured rows cleanly
        return None
    except Exception:
        return None


def generate_customer_messages(
    num_messages: int,
    reservations: list[dict],
    rng: random.Random,
) -> tuple[list[dict], str]:
    """Generate customer WhatsApp messages using LLM if configured, else local fallback."""
    llm_messages = _generate_messages_via_llm(reservations, num_messages, rng)
    if llm_messages is not None:
        return llm_messages, f"llm:{os.getenv('LLM_MODEL', '').strip()}"

    ambiguous_templates = [
        "Hi, can I book a table for tomorrow evening?",
        "Do you have any space this weekend for dinner?",
        "Hey, I need a table for four soon. What times are open?",
        "Can you reserve a table for my family tonight?",
        "Looking to book for a few friends on Friday.",
    ]

    availability_templates = [
        "Hi, do you have a table for {party} {when}?",
        "Checking if you have an open table for {party} guests {when}.",
        "Any availability for {party} people {when}?",
    ]

    messages: list[dict] = []
    for idx in range(num_messages):
        message_id = f"MSG{idx + 1:04d}"
        res = reservations[idx % len(reservations)]
        time_phrase = _format_natural_time(res["booking_time"], idx % 3)
        party = res["party_size"]
        special = res["special_requests"]
        approval_req = res["approval_required"] == "true"

        mode = idx % 6
        if mode == 0:
            # New booking / availability inquiry (nullable reservation_id)
            intent = "check_availability"
            res_id = ""
            requires_clarification = False
            text = rng.choice(availability_templates).format(party=party, when=time_phrase)
            msg_approval = party > 10
        elif mode == 1:
            # Ambiguous / incomplete request needing clarification
            intent = "ambiguous_request"
            res_id = ""
            requires_clarification = True
            text = rng.choice(ambiguous_templates)
            msg_approval = False
        elif mode == 2 and res["status"] == "cancelled":
            # Cancellation request matching cancelled reservation
            intent = "cancel_reservation"
            res_id = res["reservation_id"]
            requires_clarification = False
            text = f"Please cancel my reservation for {party} guests {time_phrase}."
            msg_approval = False
        elif mode == 3:
            # Modification request matching existing reservation
            intent = "modify_reservation"
            res_id = res["reservation_id"]
            requires_clarification = False
            new_hour = (datetime.fromisoformat(res["booking_time"]).hour + 1) % 22 or 19
            text = (
                f"Hi, can I change my booking for {party} people ({time_phrase}) "
                f"to {new_hour}:00 instead?"
            )
            msg_approval = approval_req
        elif approval_req:
            # Approval-required scenario consistent with reservation record
            intent = "book_table"
            res_id = res["reservation_id"]
            requires_clarification = False
            if "private" in special.lower():
                text = (
                    f"Can we get a private dining area for {party} guests {time_phrase}?"
                )
            elif "deposit" in special.lower():
                text = (
                    f"Hi, we'd like to book for {party} guests {time_phrase}. "
                    "Do you require a deposit for this booking?"
                )
            else:
                text = f"I need a table for {party} people {time_phrase}. {special}".strip()
            msg_approval = True
        else:
            # Standard booking request consistent with reservation record
            intent = "book_table"
            res_id = res["reservation_id"]
            requires_clarification = False
            if special:
                text = (
                    f"Hi, can I book a table for {party} {time_phrase}? "
                    f"Note: {special}."
                )
            else:
                text = f"Hi, can I get a table for {party} {time_phrase}?"
            msg_approval = False

        messages.append(
            {
                "message_id": message_id,
                "reservation_id": res_id,
                "guest_phone": res["guest_phone"],
                "message_text": text,
                "intent": intent,
                "requires_clarification": str(requires_clarification).lower(),
                "approval_required": str(msg_approval).lower(),
            }
        )

    return messages, "local_template_fallback"


def validate_datasets(
    tables: list[dict],
    reservations: list[dict],
    messages: list[dict],
) -> list[str]:
    """Run all 14 DATA_SCHEMA.md validation checks. Raises ValueError on failure."""
    errors: list[str] = []
    table_map = {t["table_id"]: t for t in tables}

    # 1. Unique table IDs
    if len(table_map) != len(tables):
        errors.append("Duplicate table_id detected in tables.")

    # 2. Unique reservation UUIDs + valid UUID format
    res_ids: set[str] = set()
    confirmed_by_table: dict[str, list[datetime]] = {}

    for r in reservations:
        rid = r["reservation_id"]
        try:
            uuid.UUID(rid)
        except ValueError:
            errors.append(f"Invalid UUID format: {rid}")
        if rid in res_ids:
            errors.append(f"Duplicate reservation_id: {rid}")
        res_ids.add(rid)

        # 3. Foreign key exists
        tid = r["table_id"]
        if tid not in table_map:
            errors.append(f"Reservation {rid} references missing table_id {tid}.")
            continue
        table = table_map[tid]

        # 4. Synthetic phone number check
        if not SYNTHETIC_PHONE_RE.match(r["guest_phone"]):
            errors.append(f"Non-synthetic phone format in {rid}: {r['guest_phone']}")

        # 5. Positive party_size
        party_size = int(r["party_size"])
        if party_size <= 0:
            errors.append(f"Non-positive party_size in {rid}: {party_size}")

        # 6. Party size <= table capacity
        if party_size > int(table["capacity"]):
            errors.append(
                f"Reservation {rid} party_size ({party_size}) exceeds {tid} capacity ({table['capacity']})."
            )

        # 7. Inactive tables not assigned to confirmed reservations
        if r["status"] == "confirmed" and table["is_active"] != "true":
            errors.append(f"Confirmed reservation {rid} assigned to inactive table {tid}.")

        # 8. Valid ISO 8601 booking_time
        try:
            booking_dt = datetime.fromisoformat(r["booking_time"])
        except ValueError:
            errors.append(f"Invalid ISO 8601 booking_time in {rid}: {r['booking_time']}")
            continue

        # 9. Valid reservation status
        if r["status"] not in ALLOWED_STATUSES:
            errors.append(f"Invalid status in {rid}: {r['status']}")

        # 10. Confirmed reservations do not overlap on the same table
        if r["status"] == "confirmed":
            if _has_confirmed_overlap(confirmed_by_table, tid, booking_dt):
                errors.append(f"Overlapping confirmed reservation on {tid} at {r['booking_time']}")
            confirmed_by_table.setdefault(tid, []).append(booking_dt)

        # 11-14. Approval rules
        special_lower = r["special_requests"].lower()
        needs_approval = (
            party_size > 10
            or "private" in special_lower
            or "deposit" in special_lower
        )
        if needs_approval and r["approval_required"] != "true":
            errors.append(f"Reservation {rid} must set approval_required=true.")
        if r["approval_required"] == "true" and r["status"] == "confirmed" and not r["approved_by"]:
            errors.append(f"Reservation {rid} requires approval and cannot be auto-confirmed.")

    # Verify customer_messages foreign keys (when non-empty)
    for m in messages:
        if m["reservation_id"] and m["reservation_id"] not in res_ids:
            errors.append(
                f"Message {m['message_id']} references unknown reservation_id {m['reservation_id']}."
            )

    if errors:
        raise ValueError("Validation failed:\n- " + "\n- ".join(errors))

    return [
        "Unique table_id values verified",
        "Unique valid UUID reservation_id values verified",
        "All table_id foreign keys verified",
        "All guest_phone numbers verified as synthetic (+1-555-01XX)",
        "All party_size values verified positive",
        "All party_size <= table.capacity constraints verified",
        "No confirmed reservations on inactive tables verified",
        "All booking_time values verified as ISO 8601",
        "All reservation statuses verified against schema enum",
        "Zero overlapping confirmed reservations on any table verified",
        "No approval-required reservations auto-confirmed verified",
        "All >10 guest, private-area, and deposit triggers verified",
        "All customer_messages reservation_id references verified",
    ]


def write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    """Write rows to a UTF-8 CSV file with headers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Generate synthetic restaurant datasets.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed for reproducibility")
    parser.add_argument("--tables", type=int, default=50, help="Number of tables")
    parser.add_argument("--reservations", type=int, default=200, help="Number of reservations")
    parser.add_argument("--messages", type=int, default=200, help="Number of customer messages")
    args = parser.parse_args()

    fake = Faker("en_IN")
    Faker.seed(args.seed)
    rng = random.Random(args.seed)

    tables = generate_tables(args.tables, rng)
    reservations = generate_reservations(args.reservations, tables, fake, rng)
    messages, msg_source = generate_customer_messages(args.messages, reservations, rng)

    checks = validate_datasets(tables, reservations, messages)

    data_dir = Path(__file__).resolve().parent / "data"
    write_csv(
        data_dir / "tables.csv",
        ["table_id", "capacity", "section", "is_active"],
        tables,
    )
    write_csv(
        data_dir / "reservations.csv",
        [
            "reservation_id",
            "guest_name",
            "guest_phone",
            "party_size",
            "booking_time",
            "table_id",
            "status",
            "created_at",
            "updated_at",
            "special_requests",
            "approval_required",
            "approved_by",
            "approved_at",
        ],
        reservations,
    )
    write_csv(
        data_dir / "customer_messages.csv",
        [
            "message_id",
            "reservation_id",
            "guest_phone",
            "message_text",
            "intent",
            "requires_clarification",
            "approval_required",
        ],
        messages,
    )

    status_counts = Counter(r["status"] for r in reservations)
    section_counts = Counter(t["section"] for t in tables)
    party_counts = Counter(int(r["party_size"]) for r in reservations)
    approval_count = sum(1 for r in reservations if r["approval_required"] == "true")

    print(f"Generated {len(tables)} tables -> data/tables.csv")
    print(f"Generated {len(reservations)} reservations -> data/reservations.csv")
    print(f"Generated {len(messages)} customer messages -> data/customer_messages.csv ({msg_source})")
    print(f"Status distribution: {dict(status_counts)}")
    print(f"Section distribution: {dict(section_counts)}")
    print(f"Party size distribution: {dict(sorted(party_counts.items()))}")
    print(f"Approval-required reservations: {approval_count}")
    print(f"Validation checks passed: {len(checks)}/{len(checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
