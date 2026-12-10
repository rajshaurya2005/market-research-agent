from __future__ import annotations

import copy
from typing import Any

from market_agent.core.constants import (
    MAX_CRYPTO,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_METALS,
    MAX_SCHEDULES,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
)
from market_agent.net_safety import validate_public_https_url

EMPTY_PROFILE: dict[str, Any] = {
    "agent": {
        "name": "",
        "tone": "concise, analytical, scannable",
    },
    "user": {
        "email": "",
        "timezone": "UTC",
    },
    "onboarding": {
        "completed": False,
        "intro_sent_at": None,
    },
    "inbox": {
        "reply_to": "",
        "processed_email_ids": [],
        "thread": {
            "subject": "",
            "root_message_id": "",
            "last_message_id": "",
            "references": [],
        },
    },
    "strategy": {
        "styles": [],
        "risk_tolerance": "",
        "time_horizon": "",
        "allow_agent_suggestions": True,
        "notes": "",
    },
    "tracking": {
        "tickers": [],
        "crypto_ids": [],
        "spot_metals": [],
        "topics": [],
        "news_feeds": [],
    },
    "briefing": {
        "format_preferences": [],
        "include_sections": [],
    },
    "schedules": [],
    "feedback_rules": [],
}

_IDENTITY_KEYS: tuple[str, ...] = ("id", "symbol", "url")
_TRACKING_QUOTAS: tuple[tuple[str, int, str], ...] = (
    ("tickers", MAX_TICKERS, "tracking.tickers"),
    ("crypto_ids", MAX_CRYPTO, "tracking.crypto_ids"),
    ("spot_metals", MAX_METALS, "tracking.spot_metals"),
    ("topics", MAX_TOPICS, "tracking.topics"),
)


def _find_identity_key(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in _IDENTITY_KEYS:
        if key in item:
            return key
    return None


def _upsert_dict_item(existing: list[Any], item: dict[str, Any], id_key: str) -> None:
    target = item.get(id_key)
    for idx, old in enumerate(existing):
        if isinstance(old, dict) and old.get(id_key) == target:
            existing[idx] = {**old, **item}
            return
    existing.append(item)


def _merge_list_item(existing: list[Any], item: Any) -> None:
    if item in existing:
        return
    id_key = _find_identity_key(item)
    if id_key is not None:
        _upsert_dict_item(existing, item, id_key)
        return
    existing.append(item)


def _merge_lists(base_list: list[Any], update_list: list[Any]) -> list[Any]:
    existing = list(base_list)
    for item in update_list:
        _merge_list_item(existing, item)
    return existing


def _merge_value(current: Any, value: Any, *, replace_lists: bool) -> Any:
    if isinstance(value, dict) and isinstance(current, dict):
        return _deep_merge(current, value, replace_lists=replace_lists)
    if isinstance(value, list) and isinstance(current, list) and not replace_lists:
        return _merge_lists(current, value)
    return copy.deepcopy(value)


def _deep_merge(
    base: dict[str, Any],
    updates: dict[str, Any],
    *,
    replace_lists: bool = False,
) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in updates.items():
        merged[key] = _merge_value(merged.get(key), value, replace_lists=replace_lists)
    return merged


def _validate_news_feed_url(raw_url: Any) -> str:
    if not isinstance(raw_url, str):
        raise ValueError("news_feeds URL must be a string.")
    return validate_public_https_url(
        raw_url,
        allow_http=False,
        max_length=MAX_URL_LENGTH,
        resolve_dns=False,
    )


def _validate_news_feed_entry(feed: Any) -> None:
    if isinstance(feed, dict):
        _validate_news_feed_url(feed.get("url"))
        return
    if isinstance(feed, str):
        _validate_news_feed_url(feed)
        return
    raise ValueError("Each news_feeds entry must be an https:// URL string or dict with 'url'.")


def _check_list_quota(container: dict[str, Any], field: str, limit: int, label: str) -> list[Any]:
    items = container.get(field) or []
    if not isinstance(items, list) or len(items) > limit:
        raise ValueError(f"{label} exceeds maximum quota of {limit}.")
    return items


def _validate_profile_constraints(profile: dict[str, Any]) -> None:
    tracking = profile.get("tracking") or {}
    if not isinstance(tracking, dict):
        raise ValueError("Profile 'tracking' section must be a dictionary.")
    for field, limit, label in _TRACKING_QUOTAS:
        _check_list_quota(tracking, field, limit, label)
    news_feeds = _check_list_quota(tracking, "news_feeds", MAX_FEEDS, "tracking.news_feeds")
    for feed in news_feeds:
        _validate_news_feed_entry(feed)
    _check_list_quota(profile, "feedback_rules", MAX_FEEDBACK_RULES, "feedback_rules")
    schedules = profile.get("schedules") or []
    if not isinstance(schedules, list) or len(schedules) > MAX_SCHEDULES:
        raise ValueError(f"schedules exceeds maximum quota of {MAX_SCHEDULES} per user.")


def _validate_update_patch(updates: dict[str, Any]) -> None:
    if not isinstance(updates, dict):
        raise ValueError("updates must be a dictionary.")
    if "inbox" in updates:
        raise ValueError("Cannot mutate protected field 'inbox' via update_profile_data.")
    if "schedules" in updates:
        raise ValueError("Cannot mutate protected field 'schedules' via update_profile_data.")
    if "user" not in updates:
        return
    user_patch = updates["user"]
    if not isinstance(user_patch, dict):
        raise ValueError("Profile 'user' patch must be a dictionary.")
    if "email" in user_patch:
        raise ValueError("Cannot mutate protected field 'user.email' via update_profile_data.")


def _is_protected_remove_path(parts: list[str]) -> bool:
    if parts[0] in {"inbox", "schedules"}:
        return True
    if parts[:2] == ["user", "email"]:
        return True
    return "processed_email_ids" in parts


def _validate_remove_path(dot_path: str) -> list[str]:
    norm = (dot_path or "").strip()
    parts = [p.strip() for p in norm.split(".") if p.strip()]
    if not parts:
        raise ValueError("Profile field path must be non-empty.")
    if _is_protected_remove_path(parts):
        raise ValueError(f"Cannot remove protected profile field '{dot_path}'.")
    return parts


__all__ = [
    "EMPTY_PROFILE",
    "_deep_merge",
    "_validate_news_feed_url",
    "_validate_profile_constraints",
    "_validate_remove_path",
    "_validate_update_patch",
]
