from __future__ import annotations

import datetime as dt
import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, BeforeValidator, ConfigDict

from market_agent.core.constants import MAX_DAILY_TIMES
from market_agent.core.time_utils import normalize_days
from market_agent.net_safety import validate_spot_metal_code

SpotMetalCode = Literal["XAU", "XAG", "XPT", "XPD", "HG"]

RemovableProfileSection = Literal[
    "tracking.tickers",
    "tracking.crypto_ids",
    "tracking.spot_metals",
    "tracking.topics",
    "tracking.news_feeds",
    "strategy.styles",
    "briefing.format_preferences",
    "briefing.include_sections",
    "feedback_rules",
]

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TICKER_RE = re.compile(r"^[A-Za-z0-9^.=_-]{1,20}$")
_CRYPTO_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LOCAL_DOMAINS = frozenset({"localhost", "localhost.localdomain"})
_LOCAL_DOMAIN_SUFFIXES = (".localhost", ".local", ".internal")
_INVALID_DOMAIN_CHARS = frozenset({"/", ":", "@"})


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def _has_email_forbidden_chars(text: str) -> bool:
    return _has_control_chars(text) or any(ch.isspace() for ch in text)


def _reject_bool_int(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for an integer field.")
    return value


def _reject_bool_float(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Boolean value is not allowed for a numeric field.")
    return value


def _coerce_optional_str(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Expected a string value.")
    return value.strip()


def _clean_address_item(item: Any) -> str:
    if not isinstance(item, str):
        raise ValueError("Each address must be a string.")
    return item.strip()


def _normalize_address_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        cleaned = value.strip()
        return [cleaned] if cleaned else []
    if not isinstance(value, (list, tuple)):
        raise ValueError("Address field must be a string or list of strings.")
    cleaned_items = (_clean_address_item(item) for item in value)
    return [item for item in cleaned_items if item]


def _validate_timezone(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Timezone must be a string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Timezone must not be empty.")
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone '{cleaned}'.") from exc
    return cleaned


def _validate_hhmm(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Time value must be a string in HH:MM format.")
    match = _HHMM_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"Time '{value}' must be in 24-hour 'HH:MM' format.")
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Time '{value}' is out of range (expected 00:00-23:59).")
    return f"{hour:02d}:{minute:02d}"


def _validate_optional_hhmm(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return _validate_hhmm(value)


def _validate_daily_times(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if len(value) > MAX_DAILY_TIMES:
        raise ValueError(f"Daily schedules allow at most {MAX_DAILY_TIMES} times.")
    return sorted({_validate_hhmm(item) for item in value})


def _validate_iso_datetime(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Timestamp must be an ISO 8601 string.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Timestamp must not be empty.")
    try:
        dt.datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid ISO 8601 timestamp '{value}'.") from exc
    return cleaned


def _validate_optional_iso_datetime(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return _validate_iso_datetime(value)


def _normalize_schedule_days(days: str | list[str] | None) -> list[str]:
    if days is None:
        return ["all"]
    if isinstance(days, str):
        return normalize_days(days)
    if not isinstance(days, list):
        raise ValueError("days must be a string, list of strings, or None.")
    if any(not isinstance(item, str) for item in days):
        raise ValueError("Each day entry must be a string.")
    return normalize_days(days)


def _validate_ticker_symbol(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Ticker symbol must be a string.")
    cleaned = value.strip()
    if not _TICKER_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid ticker symbol '{value}'.")
    return cleaned


def _validate_crypto_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Crypto ID must be a string.")
    cleaned = value.strip().lower()
    if not _CRYPTO_ID_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid CoinGecko crypto ID '{value}'.")
    return cleaned


def _validate_non_empty_str_item(item: Any, *, max_item_length: int) -> str:
    if not isinstance(item, str):
        raise ValueError("List items must be strings.")
    text = item.strip()
    if not text:
        raise ValueError("List items must not be empty.")
    if len(text) > max_item_length:
        raise ValueError(f"List item length {len(text)} exceeds max {max_item_length}.")
    return text


def _validate_non_empty_str_list(values: list[str], *, max_item_length: int) -> list[str]:
    return [_validate_non_empty_str_item(item, max_item_length=max_item_length) for item in values]


def _validate_optional_str_list(
    values: list[str] | None, *, max_item_length: int
) -> list[str] | None:
    if values is None:
        return None
    return _validate_non_empty_str_list(values, max_item_length=max_item_length)


def _validate_optional_crypto_ids(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    return [_validate_crypto_id(item) for item in values]


def _clean_domain_input(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Domain must be a string.")
    if _has_control_chars(value):
        raise ValueError("Domain must not contain control characters.")
    cleaned = value.strip().lower().removesuffix(".")
    if not cleaned or len(cleaned) > 253 or "." not in cleaned:
        raise ValueError(f"Invalid domain '{value}'.")
    if any(ch.isspace() or ch in _INVALID_DOMAIN_CHARS for ch in cleaned):
        raise ValueError(f"Invalid domain '{value}'.")
    return cleaned


def _validate_domain(value: str) -> str:
    cleaned = _clean_domain_input(value)
    labels = cleaned.split(".")
    if any(not _DNS_LABEL_RE.fullmatch(lbl) for lbl in labels):
        raise ValueError(f"Invalid domain '{value}'.")
    if not any("a" <= ch <= "z" for ch in labels[-1]):
        raise ValueError(f"Domain '{value}' must have an alphabetic TLD, not an IP address.")
    if cleaned in _LOCAL_DOMAINS or cleaned.endswith(_LOCAL_DOMAIN_SUFFIXES):
        raise ValueError(f"Restricted local domain '{value}' is not allowed.")
    return cleaned


def _validate_slug(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Identifier must be a string.")
    cleaned = value.strip().lower()
    if not _SLUG_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid identifier '{value}'. Use 1-64 characters matching [a-z0-9][a-z0-9_-]*."
        )
    return cleaned


def _validate_optional_email(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Email must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return ""
    if _has_email_forbidden_chars(cleaned):
        raise ValueError("Email must not contain whitespace or control characters.")
    if "@" not in cleaned or cleaned.startswith("@") or cleaned.endswith("@"):
        raise ValueError(f"Invalid email address '{value}'.")
    return cleaned


StrictIntNoBool = Annotated[int, BeforeValidator(_reject_bool_int)]
StrictFloatNoBool = Annotated[float, BeforeValidator(_reject_bool_float)]
ValidatedSpotMetalCode = Annotated[SpotMetalCode, BeforeValidator(validate_spot_metal_code)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


__all__ = [
    "RemovableProfileSection",
    "SpotMetalCode",
    "StrictFloatNoBool",
    "StrictIntNoBool",
    "ValidatedSpotMetalCode",
]
