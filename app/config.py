"""Centralized, validated client configuration loader (Day 17)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CLIENT_CONFIG_PATH = Path("config/client.yaml")
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class ClientConfigurationError(ValueError):
    """Raised when the client YAML configuration is missing or invalid."""


@dataclass(frozen=True)
class ManagerContact:
    phone: str
    email: str


@dataclass(frozen=True)
class DayHours:
    open_time: time
    close_time: time

    @property
    def is_overnight(self) -> bool:
        return self.close_time <= self.open_time

    def format_range(self) -> str:
        return f"{self.open_time.strftime('%H:%M')}–{self.close_time.strftime('%H:%M')}"


@dataclass(frozen=True)
class BookingRules:
    slot_duration_minutes: int
    buffer_minutes: int
    large_party_threshold: int
    sections: tuple[str, ...]


@dataclass(frozen=True)
class ClientConfig:
    config_path: Path
    restaurant_name: str
    timezone_name: str
    timezone: ZoneInfo
    cuisine: str
    language: str
    currency: str
    manager_contact: ManagerContact
    booking_rules: BookingRules
    opening_hours: dict[str, DayHours | None]
    tables_csv: Path
    reservations_csv: Path
    restaurant_policies: tuple[str, ...] = ()
    reservation_restrictions: tuple[str, ...] = ()
    needs_approval: tuple[str, ...] = ("send_message",)

    @property
    def slot_duration(self) -> timedelta:
        return timedelta(minutes=self.booking_rules.slot_duration_minutes)

    @property
    def buffer_duration(self) -> timedelta:
        return timedelta(minutes=self.booking_rules.buffer_minutes)

    @property
    def total_block_duration(self) -> timedelta:
        return self.slot_duration + self.buffer_duration

    def hours_for_date(self, target_date: date) -> DayHours | None:
        weekday_name = WEEKDAYS[target_date.weekday()]
        return self.opening_hours.get(weekday_name)

    def opening_hours_summary(self) -> str:
        unique_ranges: list[str] = []
        for day in WEEKDAYS:
            dh = self.opening_hours.get(day)
            text = dh.format_range() if dh is not None else "Closed"
            if text not in unique_ranges:
                unique_ranges.append(text)
        if len(unique_ranges) == 1:
            return f"{unique_ranges[0]} ({self.timezone_name})"
        parts = [
            f"{day[:3].title()}: {self.opening_hours[day].format_range() if self.opening_hours[day] else 'Closed'}"
            for day in WEEKDAYS
        ]
        return "; ".join(parts) + f" ({self.timezone_name})"


_CONFIG_CACHE: dict[Path, ClientConfig] = {}


def resolve_client_config_path(config_path: str | Path | None = None) -> Path:
    """Resolve the active client YAML path safely from the project root."""
    if config_path is not None:
        raw = Path(config_path)
    else:
        env_value = os.getenv("CLIENT_CONFIG_PATH", "").strip()
        raw = Path(env_value) if env_value else DEFAULT_CLIENT_CONFIG_PATH

    if not raw.is_absolute():
        raw = PROJECT_ROOT / raw
    return raw.resolve()


def _require_non_empty_str(mapping: dict[str, Any], key: str, ctx: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ClientConfigurationError(f"{ctx}.{key} must be a non-empty string.")
    return value.strip()


def _require_int(
    mapping: dict[str, Any],
    key: str,
    ctx: str,
    *,
    minimum: int,
) -> int:
    value = mapping.get(key)
    if type(value) is not int or value < minimum:
        raise ClientConfigurationError(
            f"{ctx}.{key} must be an integer >= {minimum}."
        )
    return value


def _parse_hhmm(value: Any, ctx: str) -> time:
    if not isinstance(value, str) or not HHMM_RE.fullmatch(value.strip()):
        raise ClientConfigurationError(
            f"{ctx} must be a 24-hour time string in HH:MM format."
        )
    hour_s, minute_s = value.strip().split(":", 1)
    return time(int(hour_s), int(minute_s))


def _parse_opening_hours(raw_hours: Any) -> dict[str, DayHours | None]:
    if not isinstance(raw_hours, dict) or not raw_hours:
        raise ClientConfigurationError(
            "opening_hours must be a mapping of weekday names to {open, close} or null."
        )
    normalized_input = {
        str(k).strip().lower(): v for k, v in raw_hours.items()
    }
    parsed: dict[str, DayHours | None] = {}
    for day in WEEKDAYS:
        if day not in normalized_input:
            raise ClientConfigurationError(
                f"opening_hours is missing configuration for '{day}'."
            )
        entry = normalized_input[day]
        if entry is None or (
            isinstance(entry, str) and entry.strip().lower() == "closed"
        ):
            parsed[day] = None
            continue
        if not isinstance(entry, dict):
            raise ClientConfigurationError(
                f"opening_hours.{day} must be a mapping with 'open' and 'close', or null."
            )
        open_t = _parse_hhmm(entry.get("open"), f"opening_hours.{day}.open")
        close_t = _parse_hhmm(entry.get("close"), f"opening_hours.{day}.close")
        if open_t == close_t:
            raise ClientConfigurationError(
                f"opening_hours.{day} open and close times cannot be identical."
            )
        parsed[day] = DayHours(open_time=open_t, close_time=close_t)
    return parsed


def _optional_str_tuple(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw.strip(),) if raw.strip() else ()
    if isinstance(raw, list) and all(isinstance(x, str) and x.strip() for x in raw):
        return tuple(x.strip() for x in raw)
    raise ClientConfigurationError(
        f"{field_name} must be a string or a list of non-empty strings."
    )


def _resolve_project_path(raw_path: Any, default_rel: str, field_name: str) -> Path:
    if raw_path is None:
        return (PROJECT_ROOT / default_rel).resolve()
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ClientConfigurationError(f"{field_name} must be a non-empty file path.")
    candidate = Path(raw_path.strip())
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    return candidate.resolve()


def _load_and_validate(resolved_path: Path) -> ClientConfig:
    try:
        raw_text = resolved_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ClientConfigurationError(
            f"Unable to read client configuration at {resolved_path}: {exc}"
        ) from exc

    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ClientConfigurationError(
            f"Client configuration at {resolved_path} is not valid YAML: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise ClientConfigurationError(
            f"Client configuration at {resolved_path} must be a YAML mapping."
        )

    restaurant = raw.get("restaurant")
    if not isinstance(restaurant, dict):
        raise ClientConfigurationError("restaurant section is required in client config.")
    restaurant_name = _require_non_empty_str(restaurant, "name", "restaurant")
    tz_name = _require_non_empty_str(restaurant, "timezone", "restaurant")
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ClientConfigurationError(
            f"restaurant.timezone '{tz_name}' is not a valid IANA timezone."
        ) from exc

    cuisine_raw = restaurant.get("cuisine")
    cuisine = (
        cuisine_raw.strip()
        if isinstance(cuisine_raw, str) and cuisine_raw.strip()
        else "Not specified in the client configuration"
    )
    language = (
        restaurant.get("language", "en").strip()
        if isinstance(restaurant.get("language", "en"), str)
        else "en"
    )
    currency = (
        restaurant.get("currency", "INR").strip()
        if isinstance(restaurant.get("currency", "INR"), str)
        else "INR"
    )

    contact = restaurant.get("manager_contact")
    if not isinstance(contact, dict):
        raise ClientConfigurationError(
            "restaurant.manager_contact section is required in client config."
        )
    manager_contact = ManagerContact(
        phone=_require_non_empty_str(contact, "phone", "restaurant.manager_contact"),
        email=_require_non_empty_str(contact, "email", "restaurant.manager_contact"),
    )

    rules = raw.get("booking_rules")
    if not isinstance(rules, dict):
        raise ClientConfigurationError("booking_rules section is required in client config.")
    slot_minutes = _require_int(rules, "slot_duration_minutes", "booking_rules", minimum=1)
    buffer_minutes = _require_int(rules, "buffer_minutes", "booking_rules", minimum=0)
    threshold = _require_int(rules, "large_party_threshold", "booking_rules", minimum=1)

    raw_sections = rules.get("sections")
    if (
        not isinstance(raw_sections, list)
        or not raw_sections
        or not all(isinstance(s, str) and s.strip() for s in raw_sections)
    ):
        raise ClientConfigurationError(
            "booking_rules.sections must be a non-empty list of non-empty strings."
        )
    deduped_sections: list[str] = []
    seen_sections: set[str] = set()
    for s in raw_sections:
        cleaned = s.strip()
        key = cleaned.casefold()
        if key in seen_sections:
            raise ClientConfigurationError(
                f"booking_rules.sections contains duplicate section '{cleaned}'."
            )
        seen_sections.add(key)
        deduped_sections.append(cleaned)

    booking_rules = BookingRules(
        slot_duration_minutes=slot_minutes,
        buffer_minutes=buffer_minutes,
        large_party_threshold=threshold,
        sections=tuple(deduped_sections),
    )

    opening_hours = _parse_opening_hours(raw.get("opening_hours"))

    data_cfg = raw.get("data")
    if data_cfg is not None and not isinstance(data_cfg, dict):
        raise ClientConfigurationError("data section must be a YAML mapping when provided.")
    data_cfg = data_cfg or {}
    tables_csv = _resolve_project_path(
        data_cfg.get("tables_csv"), "data/tables.csv", "data.tables_csv"
    )
    reservations_csv = _resolve_project_path(
        data_cfg.get("reservations_csv"),
        "data/reservations.csv",
        "data.reservations_csv",
    )

    policies = _optional_str_tuple(
        raw.get("restaurant_policies"), "restaurant_policies"
    )
    restrictions = _optional_str_tuple(
        raw.get("reservation_restrictions"), "reservation_restrictions"
    )
    needs_approval = _optional_str_tuple(
        raw.get("needs_approval", ["send_message"]), "needs_approval"
    )

    return ClientConfig(
        config_path=resolved_path,
        restaurant_name=restaurant_name,
        timezone_name=tz_name,
        timezone=tz,
        cuisine=cuisine,
        language=language,
        currency=currency,
        manager_contact=manager_contact,
        booking_rules=booking_rules,
        opening_hours=opening_hours,
        tables_csv=tables_csv,
        reservations_csv=reservations_csv,
        restaurant_policies=policies,
        reservation_restrictions=restrictions,
        needs_approval=needs_approval,
    )


def get_client_config(config_path: str | Path | None = None) -> ClientConfig:
    """Return the cached validated ClientConfig for the active or given path."""
    resolved = resolve_client_config_path(config_path)
    cached = _CONFIG_CACHE.get(resolved)
    if cached is not None:
        return cached
    loaded = _load_and_validate(resolved)
    _CONFIG_CACHE[resolved] = loaded
    return loaded


def reload_client_config(config_path: str | Path | None = None) -> ClientConfig:
    """Clear cached configuration and reload from disk (useful for tests/switching)."""
    if config_path is None:
        _CONFIG_CACHE.clear()
        resolved = resolve_client_config_path()
    else:
        resolved = resolve_client_config_path(config_path)
        _CONFIG_CACHE.pop(resolved, None)
    loaded = _load_and_validate(resolved)
    _CONFIG_CACHE[resolved] = loaded
    return loaded


def clear_client_config_cache() -> None:
    """Clear all cached client configurations."""
    _CONFIG_CACHE.clear()
