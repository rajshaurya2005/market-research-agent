from __future__ import annotations

import datetime as dt
import math
import threading
from dataclasses import dataclass, field
from typing import Any

from market_agent.config_store import load_profile
from market_agent.db import mark_email_status
from market_agent.dispatcher.commands import (
    _consume_inbound_llm_quota,
    _handle_quick_command,
    _is_auto_reply_message,
    _send_cooldown_reply_if_allowed,
    extract_clean_reply_text,
    parse_quick_command,
)
from market_agent.dispatcher.config import resolve_dispatcher_attr
from market_agent.tools import fetch_and_screen_inbox


@dataclass
class TickContext:
    uid: str
    resolved_session: str
    effective_dry_run: bool
    use_session: bool
    run_schedule_id: str | None
    webhook_email_ids: list[str] | None
    skip_inbox_poll: bool
    quiet_idle: bool
    stop_event: threading.Event | None
    now_utc: dt.datetime
    now_iso: str
    profile: dict[str, Any]
    inbox_payload: dict[str, Any] | None = None
    llm_emails: list[dict[str, Any]] = field(default_factory=list)
    llm_email_ids: list[str] = field(default_factory=list)
    fast_path_acted: bool = False
    due_schedules: list[dict[str, Any]] = field(default_factory=list)
    slot_iso: str | None = None
    triage_meta: dict[str, float] = field(default_factory=dict)


def _coerce_triage_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _lookup_triage_key(src: dict[str, Any], primary: str, fallback: str) -> float | None:
    for key in (primary, fallback):
        if key in src:
            parsed = _coerce_triage_float(src[key])
            if parsed is not None:
                return parsed
    return None


def _extract_msg_triage_score(msg: dict[str, Any], primary: str, fallback: str) -> float:
    sources = (msg.get("guard_metadata"), msg.get("triage_meta"), msg.get("metadata"), msg)
    for src in sources:
        if not isinstance(src, dict):
            continue
        parsed = _lookup_triage_key(src, primary, fallback)
        if parsed is not None:
            return parsed
    return 0.0


def aggregate_triage_meta(llm_emails: list[dict[str, Any]]) -> dict[str, float]:
    valid_msgs = [m for m in llm_emails if isinstance(m, dict)]
    if not valid_msgs:
        return {}
    deep = max(_extract_msg_triage_score(m, "triage_deep_research", "deep_score") for m in valid_msgs)
    multi = max(_extract_msg_triage_score(m, "triage_multi_question", "multi_question") for m in valid_msgs)
    settings = min(_extract_msg_triage_score(m, "triage_settings_only", "settings_only") for m in valid_msgs)
    return {
        "triage_deep_research": round(deep, 4),
        "triage_settings_only": round(settings, 4),
        "triage_multi_question": round(multi, 4),
    }


def _mark_if_id(uid: str, eid: str) -> None:
    if eid:
        mark_email_status(uid, eid, "processed")


def fetch_unread_inbox(ctx: TickContext) -> list[dict[str, Any]]:
    fetch_fn = resolve_dispatcher_attr("fetch_and_screen_inbox", fetch_and_screen_inbox)
    if ctx.webhook_email_ids:
        ctx.inbox_payload = fetch_fn(email_ids=ctx.webhook_email_ids)
    elif not ctx.skip_inbox_poll:
        ctx.inbox_payload = fetch_fn()

    if not isinstance(ctx.inbox_payload, dict) or ctx.inbox_payload.get("status") != "ok":
        return []
    raw_emails = ctx.inbox_payload.get("emails") or []
    return [m for m in raw_emails if isinstance(m, dict) and not m.get("already_processed")]


def _triage_single_email(ctx: TickContext, msg: dict[str, Any]) -> bool:
    eid = str(msg.get("id") or "").strip()
    if _is_auto_reply_message(msg):
        _mark_if_id(ctx.uid, eid)
        ctx.fast_path_acted = True
        return False

    if msg.get("security_status") != "untrusted_review":
        cleaned_text = extract_clean_reply_text(msg)
        if not cleaned_text:
            _mark_if_id(ctx.uid, eid)
            ctx.fast_path_acted = True
            return False

        cmd = parse_quick_command(cleaned_text)
        if cmd is not None:
            mutated = _handle_quick_command(
                ctx.uid,
                cmd,
                eid,
                ctx.now_utc,
                effective_dry_run=ctx.effective_dry_run,
            )
            ctx.fast_path_acted = True
            return mutated

    ctx.llm_emails.append(msg)
    if eid:
        ctx.llm_email_ids.append(eid)
    return False


def triage_inbox_emails(ctx: TickContext, unread_emails: list[dict[str, Any]]) -> None:
    profile_mutated = False
    for msg in unread_emails:
        if _triage_single_email(ctx, msg):
            profile_mutated = True
    if profile_mutated:
        ctx.profile = load_profile(user_id=ctx.uid)
    ctx.triage_meta = aggregate_triage_meta(ctx.llm_emails)


def enforce_inbound_quota(ctx: TickContext) -> None:
    if not ctx.llm_emails:
        return
    allowed, retry_after_mins = _consume_inbound_llm_quota(ctx.uid, ctx.now_utc)
    if allowed:
        return
    _send_cooldown_reply_if_allowed(
        ctx.uid,
        ctx.profile,
        ctx.now_utc,
        ctx.now_iso,
        retry_after_mins,
        effective_dry_run=ctx.effective_dry_run,
    )
    for eid in ctx.llm_email_ids:
        mark_email_status(ctx.uid, eid, "processed")
    ctx.llm_emails = []
    ctx.llm_email_ids = []
    ctx.triage_meta = {}
    ctx.fast_path_acted = True


def build_filtered_inbox(ctx: TickContext) -> dict[str, Any] | None:
    if not isinstance(ctx.inbox_payload, dict):
        return None
    filtered = dict(ctx.inbox_payload)
    filtered["emails"] = list(ctx.llm_emails)
    filtered["unread_count"] = len(ctx.llm_emails)
    filtered["has_untrusted_review"] = any(
        m.get("security_status") == "untrusted_review" for m in ctx.llm_emails
    )
    return filtered


__all__ = [
    "TickContext",
    "aggregate_triage_meta",
    "build_filtered_inbox",
    "enforce_inbound_quota",
    "fetch_unread_inbox",
    "triage_inbox_emails",
]
