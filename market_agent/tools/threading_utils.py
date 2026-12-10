from __future__ import annotations

from typing import Any

from market_agent.config_store import mutate_profile
from market_agent.core.mail_headers import (
    normalize_references,
    sanitize_header_id,
    strip_reply_prefix,
)
from market_agent.tools.context import _MAX_THREAD_REFERENCES, resolve_tool_attr


def _strip_reply_prefix(subject: str) -> str:
    return strip_reply_prefix(subject)


def _sanitize_header_id(value: str) -> str:
    return sanitize_header_id(value)


def _normalize_references(root_id: str, refs: list[str]) -> list[str]:
    return normalize_references(root_id, refs, max_references=_MAX_THREAD_REFERENCES)


def _update_thread_state(
    profile: dict[str, Any],
    *,
    clean_mid: str,
    base_subject: str,
) -> dict[str, Any]:
    inbox = profile.setdefault("inbox", {})
    thread = dict(inbox.get("thread") or {})
    if not thread.get("subject") and base_subject:
        thread["subject"] = base_subject
    if clean_mid:
        if not thread.get("root_message_id"):
            thread["root_message_id"] = clean_mid
        thread["last_message_id"] = clean_mid
        refs = list(thread.get("references") or [])
        refs.append(clean_mid)
        thread["references"] = _normalize_references(thread["root_message_id"], refs)
    inbox["thread"] = thread
    return profile


def _record_thread_message(
    message_id: str = "",
    subject: str = "",
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    base_subject = _strip_reply_prefix(subject)
    clean_mid = _sanitize_header_id(message_id)
    mutate_fn = resolve_tool_attr("mutate_profile", mutate_profile)
    updated = mutate_fn(
        lambda profile: _update_thread_state(
            profile,
            clean_mid=clean_mid,
            base_subject=base_subject,
        ),
        user_id=user_id,
    )
    return updated.get("inbox", {}).get("thread", {})
