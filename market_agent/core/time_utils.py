from __future__ import annotations

import datetime as dt
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from market_agent.core.constants import (
    ALL_DAY_NUMS,
    CANONICAL_DAYS,
    DEFAULT_SCHEDULE_LEAD_TIME_SECONDS,
    MARKET_DAY_NUMS,
    MIN_INTERVAL_MINUTES,
    WEEKDAY_MAP,
)

_MARKET_DAY_ALIASES: frozenset[str] = frozenset(
    {"weekdays", "market_days", "market-days", "market days"}
)
_WEEKEND_ALIASES: frozenset[str] = frozenset({"weekend", "weekends"})
_ALL_DAY_ALIASES: frozenset[str] = frozenset({"all", "daily", "every_day"})


def utc_now(now_utc: dt.datetime | None = None) -> dt.datetime:
    if now_utc is None:
        return dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=dt.timezone.utc)
    return now_utc.astimezone(dt.timezone.utc)


def format_utc_iso(value: dt.datetime, *, timespec: str = "seconds") -> str:
    return utc_now(value).isoformat(timespec=timespec)


def utc_now_iso(now_utc: dt.datetime | None = None, *, timespec: str = "seconds") -> str:
    return utc_now(now_utc).isoformat(timespec=timespec)


def parse_utc_iso_strict(value: str) -> dt.datetime:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Timestamp must be a non-empty ISO 8601 string.")
    parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def parse_utc_iso(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    return parse_utc_iso_strict(raw)


def resolve_timezone(tz_name: str | None, fallback: str = "UTC") -> tuple[str, ZoneInfo]:
    candidate = (tz_name or "").strip() or (fallback or "UTC").strip() or "UTC"
    try:
        return candidate, ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValueError(
            f"Unknown IANA timezone '{candidate}'. Use a valid name such as 'Asia/Kolkata', 'America/New_York', or 'UTC'."
        ) from exc


def parse_hhmm(value: str) -> tuple[int, int]:
    text = (value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"Time '{value}' must be in 24-hour 'HH:MM' format (e.g. '09:30').")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time '{value}' is out of range (expected 00:00–23:59).")
    return hour, minute


def _extract_day_tokens(days: str | list[str]) -> list[str]:
    if isinstance(days, str):
        return [t.strip().lower() for t in days.split(",") if t.strip()]
    return [str(t).strip().lower() for t in days if str(t).strip()]


def _resolve_day_token(tok: str) -> set[int]:
    if tok in _MARKET_DAY_ALIASES:
        return set(MARKET_DAY_NUMS)
    if tok in _WEEKEND_ALIASES:
        return {5, 6}
    if tok in WEEKDAY_MAP:
        return {WEEKDAY_MAP[tok]}
    raise ValueError(
        f"Unknown day token '{tok}'. Use 'all', 'market_days', 'weekdays', or day names like 'mon'..'sun'."
    )


def _resolve_day_nums(tokens: list[str]) -> set[int]:
    resolved_nums: set[int] = set()
    for tok in tokens:
        resolved_nums.update(_resolve_day_token(tok))
    return resolved_nums


def normalize_days(days: str | list[str] | None) -> list[str]:
    if days is None:
        return ["all"]
    tokens = _extract_day_tokens(days)
    if not tokens or any(tok in _ALL_DAY_ALIASES for tok in tokens):
        return ["all"]
    if set(tokens) <= _MARKET_DAY_ALIASES:
        return ["market_days"]
    resolved_nums = _resolve_day_nums(tokens)
    if resolved_nums == ALL_DAY_NUMS:
        return ["all"]
    if resolved_nums == MARKET_DAY_NUMS:
        return ["market_days"]
    return [CANONICAL_DAYS[idx] for idx in sorted(resolved_nums)]


def get_schedule_lead_time_seconds() -> int:
    raw = (os.getenv("SCHEDULE_LEAD_TIME_SECONDS") or "").strip()
    if not raw:
        return DEFAULT_SCHEDULE_LEAD_TIME_SECONDS
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_SCHEDULE_LEAD_TIME_SECONDS


def get_min_interval_minutes() -> int:
    raw = (os.getenv("MIN_SCHEDULE_INTERVAL_MINUTES") or "").strip()
    if not raw:
        return MIN_INTERVAL_MINUTES
    try:
        parsed = int(raw)
    except ValueError:
        return MIN_INTERVAL_MINUTES
    return max(1, parsed)


__all__ = [
    "format_utc_iso",
    "get_min_interval_minutes",
    "get_schedule_lead_time_seconds",
    "normalize_days",
    "parse_hhmm",
    "parse_utc_iso",
    "parse_utc_iso_strict",
    "resolve_timezone",
    "utc_now",
    "utc_now_iso",
]
