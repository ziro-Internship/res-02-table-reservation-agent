"""Deterministic input validation, house-rule enforcement, and HITL checks (Day 11)."""

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from app.config import ClientConfigurationError, get_client_config

CONFIG_FILE = Path(__file__).resolve().parents[1] / "config" / "client.yaml"
KNOWLEDGE_POLICIES_FILE = (
    Path(__file__).resolve().parents[1] / "knowledge" / "restaurant_policies.md"
)
SLOT_DURATION = timedelta(minutes=90)

E164_PATTERN = re.compile(r"^\+[1-9]\d{6,14}$")
FORMATTING_CHARS_RE = re.compile(r"[\s().-]+")
HOURS_RANGE_RE = re.compile(
    r"(\d{1,2}:\d{2})\s*(?:to|[-–—])\s*(\d{1,2}:\d{2})", re.IGNORECASE
)
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_PATTERN = re.compile(r"^\d{2}:\d{2}$")

SENSITIVE_KEYWORDS = ("private", "deposit", "advance payment", "prepayment")


def validate_party_size(party_size: Any) -> tuple[int | None, str | None]:
    """Validate that party_size is a strict positive integer."""
    if type(party_size) is not int:
        return None, "Please provide a valid number of guests (a positive integer)."
    if party_size <= 0:
        return None, "Please provide a valid number of guests (greater than zero)."
    return party_size, None


def validate_and_normalize_e164(phone_number: Any) -> tuple[str | None, str | None]:
    """Validate an international phone number and normalize it to E.164 (+<digits>)."""
    if not isinstance(phone_number, str):
        return None, "Phone number must be provided as text in E.164 format (e.g., +15550101)."

    raw = phone_number.strip()
    if not raw:
        return None, "Phone number is required."

    cleaned = FORMATTING_CHARS_RE.sub("", raw)
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]

    if not E164_PATTERN.fullmatch(cleaned):
        return (
            None,
            "Invalid phone number. Use E.164 format with country code (e.g., +15550101 or +919876543210).",
        )
    return cleaned, None


def _parse_hhmm(value: str) -> time:
    hour_s, minute_s = value.split(":", 1)
    return time(int(hour_s), int(minute_s))


def load_operating_hours(
    config_path: Path | None = None,
    policies_path: Path | None = None,
) -> tuple[tuple[time, time, ZoneInfo] | None, str | None]:
    """Load restaurant opening/closing hours and timezone from config or RAG policies.

    Fails safely if operating hours cannot be reliably determined.
    """
    cfg_path = config_path if config_path is not None else CONFIG_FILE
    pol_path = policies_path if policies_path is not None else KNOWLEDGE_POLICIES_FILE

    raw_config: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_config = loaded
        except (OSError, yaml.YAMLError) as exc:
            return None, f"Unable to read restaurant configuration: {exc}"

    tz_name = str(raw_config.get("timezone", "")).strip() or "Asia/Kolkata"
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return None, f"Configured timezone '{tz_name}' is invalid."

    hours_text = raw_config.get("opening_hours")
    if isinstance(hours_text, str) and hours_text.strip():
        match = HOURS_RANGE_RE.search(hours_text)
        if match:
            try:
                opening = _parse_hhmm(match.group(1))
                closing = _parse_hhmm(match.group(2))
                if opening < closing:
                    return (opening, closing, tz), None
            except ValueError:
                pass
        return None, "Configured opening_hours format is invalid."

    if pol_path.exists():
        try:
            policy_text = pol_path.read_text(encoding="utf-8")
        except OSError:
            policy_text = ""
        for line in policy_text.splitlines():
            if "operating hours" in line.lower():
                match = HOURS_RANGE_RE.search(line)
                if match:
                    try:
                        opening = _parse_hhmm(match.group(1))
                        closing = _parse_hhmm(match.group(2))
                        if opening < closing:
                            return (opening, closing, tz), None
                    except ValueError:
                        pass

    return (
        None,
        "Restaurant operating hours are not configured. Please confirm hours with staff.",
    )


def validate_reservation_datetime(
    booking_time: str | None = None,
    *,
    reservation_date: str | None = None,
    reservation_time: str | None = None,
    config_path: Path | None = None,
    policies_path: Path | None = None,
    now: datetime | None = None,
) -> tuple[datetime | None, str | None]:
    """Validate booking date/time against future-only and configured operating hours."""
    if config_path is None and policies_path is None:
        try:
            cfg = get_client_config()
            # Use centralized ClientConfig when no explicit legacy test paths are passed.
            return _validate_with_client_config(
                cfg,
                booking_time=booking_time,
                reservation_date=reservation_date,
                reservation_time=reservation_time,
                now=now,
            )
        except ClientConfigurationError as exc:
            return None, str(exc)

    hours_info, hours_error = load_operating_hours(
        config_path=config_path, policies_path=policies_path
    )
    if hours_error is not None or hours_info is None:
        return None, hours_error or "Restaurant operating hours are unavailable."

    opening, closing, tz = hours_info

    if booking_time is not None:
        if not isinstance(booking_time, str) or not booking_time.strip():
            return None, "booking_time must be a valid ISO 8601 timestamp."
        normalized = booking_time.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None, "booking_time must be a valid ISO 8601 timestamp."
        if parsed.utcoffset() is None:
            local_dt = parsed.replace(tzinfo=tz)
        else:
            local_dt = parsed.astimezone(tz)
    else:
        if not isinstance(reservation_date, str) or not DATE_PATTERN.fullmatch(
            reservation_date.strip()
        ):
            return None, "reservation_date must use YYYY-MM-DD format."
        if not isinstance(reservation_time, str) or not TIME_PATTERN.fullmatch(
            reservation_time.strip()
        ):
            return None, "reservation_time must use HH:MM format."
        try:
            parsed_date = date.fromisoformat(reservation_date.strip())
            parsed_time = time.fromisoformat(reservation_time.strip())
        except ValueError:
            return None, "reservation_date or reservation_time is not valid."
        local_dt = datetime.combine(parsed_date, parsed_time, tzinfo=tz)

    reference_now = now.astimezone(tz) if now and now.utcoffset() else (
        now.replace(tzinfo=tz) if now else datetime.now(tz)
    )
    if local_dt < reference_now:
        return None, "That reservation date has already passed (cannot be in the past). Please choose a future date."

    opening_dt = datetime.combine(local_dt.date(), opening, tzinfo=tz)
    closing_dt = datetime.combine(local_dt.date(), closing, tzinfo=tz)
    if local_dt < opening_dt or local_dt + SLOT_DURATION > closing_dt:
        return (
            None,
            f"Reservations must start at or after {opening.strftime('%H:%M')} "
            f"and finish by {closing.strftime('%H:%M')} ({tz.key}).",
        )

    return local_dt, None


def _validate_with_client_config(
    cfg: Any,
    *,
    booking_time: str | None = None,
    reservation_date: str | None = None,
    reservation_time: str | None = None,
    now: datetime | None = None,
) -> tuple[datetime | None, str | None]:
    tz = cfg.timezone
    if booking_time is not None:
        if not isinstance(booking_time, str) or not booking_time.strip():
            return None, "booking_time must be a valid ISO 8601 timestamp."
        normalized = booking_time.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None, "booking_time must be a valid ISO 8601 timestamp."
        local_dt = parsed.replace(tzinfo=tz) if parsed.utcoffset() is None else parsed.astimezone(tz)
    else:
        if not isinstance(reservation_date, str) or not DATE_PATTERN.fullmatch(
            reservation_date.strip()
        ):
            return None, "reservation_date must use YYYY-MM-DD format."
        if not isinstance(reservation_time, str) or not TIME_PATTERN.fullmatch(
            reservation_time.strip()
        ):
            return None, "reservation_time must use HH:MM format."
        try:
            parsed_date = date.fromisoformat(reservation_date.strip())
            parsed_time = time.fromisoformat(reservation_time.strip())
        except ValueError:
            return None, "reservation_date or reservation_time is not valid."
        local_dt = datetime.combine(parsed_date, parsed_time, tzinfo=tz)

    reference_now = (
        now.astimezone(tz)
        if now and now.utcoffset()
        else (now.replace(tzinfo=tz) if now else datetime.now(tz))
    )
    if local_dt < reference_now:
        return None, "That reservation date has already passed (cannot be in the past). Please choose a future date."

    from app.tools.reservation_tools import _validate_within_operating_hours

    hours_ok, hours_err = _validate_within_operating_hours(local_dt, cfg)
    if not hours_ok:
        return None, hours_err
    return local_dt, None


def evaluate_approval_requirement(
    tool_name: str,
    args: dict[str, Any],
) -> tuple[bool, str | None]:
    """Deterministically check whether a tool call requires human manager approval."""
    if tool_name in {"send_message", "send_whatsapp_message"}:
        return True, "Outbound customer message requires manager approval."

    if tool_name != "save_reservation":
        return False, None

    action = str(args.get("action", "")).strip().lower()
    if action not in {"create", "update"}:
        return False, None

    threshold = get_client_config().booking_rules.large_party_threshold
    reasons: list[str] = []
    party_size = args.get("party_size")
    if type(party_size) is int and party_size > threshold:
        reasons.append(f"party size ({party_size}) exceeds {threshold} guests")

    special_requests = str(args.get("special_requests") or "").casefold()
    if "private" in special_requests:
        reasons.append("private dining area requested")
    if any(kw in special_requests for kw in ("deposit", "advance payment", "prepayment")):
        reasons.append("deposit or advance payment requested")

    if reasons:
        return True, "Manager approval required: " + "; ".join(reasons) + "."
    return False, None


def validate_tool_call(
    tool_name: str,
    args: dict[str, Any],
    *,
    config_path: Path | None = None,
    policies_path: Path | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Validate and sanitize tool arguments before tool execution."""
    sanitized = dict(args)

    if tool_name == "find_available_tables":
        party_size, err = validate_party_size(args.get("party_size"))
        if err:
            return sanitized, err
        _, dt_err = validate_reservation_datetime(
            reservation_date=args.get("reservation_date"),
            reservation_time=args.get("reservation_time"),
            config_path=config_path,
            policies_path=policies_path,
        )
        if dt_err:
            return sanitized, dt_err
        return sanitized, None

    if tool_name == "get_reservation_by_phone":
        normalized_phone, phone_err = validate_and_normalize_e164(args.get("phone_number"))
        if phone_err:
            return sanitized, phone_err
        sanitized["phone_number"] = normalized_phone
        return sanitized, None

    if tool_name == "send_whatsapp_message":
        normalized_phone, phone_err = validate_and_normalize_e164(args.get("to_phone"))
        if phone_err:
            return sanitized, phone_err
        sanitized["to_phone"] = normalized_phone
        return sanitized, None

    if tool_name == "save_reservation":
        action = str(args.get("action", "")).strip().lower()
        normalized_phone, phone_err = validate_and_normalize_e164(args.get("guest_phone"))
        if phone_err:
            return sanitized, f"guest_phone error: {phone_err}"
        sanitized["guest_phone"] = normalized_phone

        if action == "create" or args.get("party_size") is not None:
            party_size, size_err = validate_party_size(args.get("party_size"))
            if size_err:
                return sanitized, size_err
            sanitized["party_size"] = party_size

        if action == "create" or args.get("booking_time") is not None:
            local_dt, dt_err = validate_reservation_datetime(
                booking_time=args.get("booking_time"),
                config_path=config_path,
                policies_path=policies_path,
            )
            if dt_err or local_dt is None:
                return sanitized, dt_err
            sanitized["booking_time"] = local_dt.isoformat()

        return sanitized, None

    return sanitized, None
