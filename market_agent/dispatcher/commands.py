from __future__ import annotations

import datetime as dt
from typing import Any

from market_agent.config_store import load_profile, mutate_profile
from market_agent.core import (
    COOLDOWN_REPLY_HOURLY_LIMIT,
    DEFAULT_USER_ID,
    INBOUND_DAILY_LIMIT,
    INBOUND_HOURLY_LIMIT,
    PAUSE_COMMAND_TOKENS,
    RESUME_COMMAND_TOKENS,
)
from market_agent.db import (
    check_and_record_rate_limit,
    check_rate_limit,
    get_user_lock,
    mark_email_status,
)
from market_agent.dispatcher.config import (
    COOLDOWN_REPLY_RATE_BUCKET,
    INBOUND_LLM_RATE_BUCKET,
    resolve_dispatcher_attr,
)
from market_agent.dispatcher.reply_parser import (
    _AUTO_REPLY_LOCAL_PARTS,
    _AUTO_REPLY_PRECEDENCE_VALUES,
    _BLOCKQUOTE_RE,
    _BLOCK_BREAK_RE,
    _DOCTYPE_RE,
    _HEADER_LINE_RE,
    _HTML_COMMENT_RE,
    _HTML_TAG_RE,
    _KNOWN_HTML_TAG_RE,
    _MOBILE_SIG_RE,
    _ON_START_RE,
    _ON_WROTE_RE,
    _ORIG_MSG_RE,
    _SIG_DELIM_RE,
    _SINGLE_CMD_RE,
    _STYLE_SCRIPT_RE,
    _WROTE_END_RE,
    _is_auto_reply_message,
    _normalize_headers_map,
    _strip_html_if_present,
    extract_clean_reply_text,
    parse_quick_command,
)
from market_agent.email_renderer import (
    render_command_reply,
    render_cooldown_email,
    render_onboarding_email,
)
from market_agent.scheduler import compute_next_run_at
from market_agent.tools import send_deterministic_email


def _apply_pause_schedules(uid: str) -> dict[str, Any]:
    def _mutate(current: dict[str, Any]) -> dict[str, Any]:
        schedules = list(current.get("schedules") or [])
        for sched in schedules:
            if isinstance(sched, dict):
                sched["enabled"] = False
                sched["next_run_at"] = None
        current["schedules"] = schedules
        return current

    return mutate_profile(_mutate, user_id=uid)


def _resume_single_schedule(sched: dict[str, Any], default_tz: str, now_utc: dt.datetime) -> None:
    kind = str(sched.get("kind") or "").strip().lower()
    if kind == "once" and sched.get("last_run_at"):
        return
    sched["enabled"] = True
    sched["failure_count"] = 0
    sched["backoff_until"] = None
    sched.pop("last_error", None)
    sched.pop("last_error_at", None)
    try:
        sched["next_run_at"] = compute_next_run_at(
            sched,
            default_timezone=default_tz,
            after_utc=now_utc,
        )
    except ValueError:
        sched["next_run_at"] = None


def _apply_resume_schedules(uid: str, now_utc: dt.datetime) -> dict[str, Any]:
    def _mutate(current: dict[str, Any]) -> dict[str, Any]:
        default_tz = (current.get("user") or {}).get("timezone") or "UTC"
        schedules = list(current.get("schedules") or [])
        for sched in schedules:
            if isinstance(sched, dict):
                _resume_single_schedule(sched, default_tz, now_utc)
        current["schedules"] = schedules
        return current

    return mutate_profile(_mutate, user_id=uid)


def _consume_inbound_llm_quota(uid: str, now_utc: dt.datetime) -> tuple[bool, int]:
    with get_user_lock(uid):
        daily_ok = check_rate_limit(
            uid,
            INBOUND_LLM_RATE_BUCKET,
            INBOUND_DAILY_LIMIT,
            86400,
            now_utc=now_utc,
        )
        if not daily_ok:
            return False, 60
        hourly_ok = check_and_record_rate_limit(
            uid,
            INBOUND_LLM_RATE_BUCKET,
            INBOUND_HOURLY_LIMIT,
            3600,
            now_utc=now_utc,
        )
        return (True, 0) if hourly_ok else (False, 60)


def _handle_quick_command(
    uid: str,
    cmd: str,
    email_id: str,
    now_utc: dt.datetime,
    *,
    effective_dry_run: bool,
) -> bool:
    if cmd in PAUSE_COMMAND_TOKENS:
        updated_profile = _apply_pause_schedules(uid)
    elif cmd in RESUME_COMMAND_TOKENS:
        updated_profile = _apply_resume_schedules(uid, now_utc)
    else:
        updated_profile = load_profile(user_id=uid)

    schedules = list(updated_profile.get("schedules") or [])
    subject_hint, html_body, plain_text = render_command_reply(cmd, updated_profile, schedules)
    key_suffix = email_id or now_utc.isoformat(timespec="seconds")[:16]
    send_fn = resolve_dispatcher_attr("send_deterministic_email", send_deterministic_email)
    send_res = send_fn(
        uid,
        subject_hint,
        html_body,
        plain_text,
        idempotency_key=f"cmd/{uid}/{cmd.lower()}/{key_suffix}"[:256],
        dry_run=effective_dry_run,
        count_rate_limit=False,
        use_thread=True,
    )
    if email_id and send_res.get("status") in {"sent", "preview_saved"}:
        mark_email_status(uid, email_id, "processed")
    return cmd in PAUSE_COMMAND_TOKENS or cmd in RESUME_COMMAND_TOKENS


def _record_intro_sent(uid: str, now_iso: str) -> None:
    def _mark_intro(current: dict[str, Any]) -> dict[str, Any]:
        ob = dict(current.get("onboarding") or {})
        ob["intro_sent_at"] = now_iso
        current["onboarding"] = ob
        return current

    mutate_profile(_mark_intro, user_id=uid)


def _send_zero_llm_onboarding_intro(
    uid: str,
    profile: dict[str, Any],
    now_iso: str,
    *,
    effective_dry_run: bool,
) -> bool:
    agent_name = str((profile.get("agent") or {}).get("name") or "")
    user_tz = str((profile.get("user") or {}).get("timezone") or "UTC")
    _, html_body, plain_text = render_onboarding_email(agent_name, user_tz)
    root_subject = (
        "Your Personal Financial Research Agent"
        if uid == DEFAULT_USER_ID
        else f"Your Personal Financial Research Agent ({uid})"
    )
    send_fn = resolve_dispatcher_attr("send_deterministic_email", send_deterministic_email)
    send_res = send_fn(
        uid,
        root_subject,
        html_body,
        plain_text,
        idempotency_key=f"onboarding-intro/{uid}/{now_iso[:16]}",
        dry_run=effective_dry_run,
        count_rate_limit=False,
        use_thread=True,
    )
    status = str(send_res.get("status") or "").strip().lower()
    if not effective_dry_run and status == "sent":
        _record_intro_sent(uid, now_iso)
    return status in {"sent", "preview_saved"}


def _send_cooldown_reply_if_allowed(
    uid: str,
    profile: dict[str, Any],
    now_utc: dt.datetime,
    now_iso: str,
    retry_after_mins: int,
    *,
    effective_dry_run: bool,
) -> None:
    allowed = check_and_record_rate_limit(
        uid,
        COOLDOWN_REPLY_RATE_BUCKET,
        COOLDOWN_REPLY_HOURLY_LIMIT,
        3600,
        now_utc=now_utc,
    )
    if not allowed:
        return
    agent_name = str((profile.get("agent") or {}).get("name") or "")
    subject_hint, html_body, plain_text = render_cooldown_email(agent_name, retry_after_mins)
    send_fn = resolve_dispatcher_attr("send_deterministic_email", send_deterministic_email)
    send_fn(
        uid,
        subject_hint,
        html_body,
        plain_text,
        idempotency_key=f"cooldown/{uid}/{now_iso[:13]}",
        dry_run=effective_dry_run,
        count_rate_limit=False,
        use_thread=True,
    )


__all__ = [
    "_AUTO_REPLY_LOCAL_PARTS",
    "_AUTO_REPLY_PRECEDENCE_VALUES",
    "_BLOCKQUOTE_RE",
    "_BLOCK_BREAK_RE",
    "_DOCTYPE_RE",
    "_HEADER_LINE_RE",
    "_HTML_COMMENT_RE",
    "_HTML_TAG_RE",
    "_KNOWN_HTML_TAG_RE",
    "_MOBILE_SIG_RE",
    "_ON_START_RE",
    "_ON_WROTE_RE",
    "_ORIG_MSG_RE",
    "_SIG_DELIM_RE",
    "_SINGLE_CMD_RE",
    "_STYLE_SCRIPT_RE",
    "_WROTE_END_RE",
    "_apply_pause_schedules",
    "_apply_resume_schedules",
    "_consume_inbound_llm_quota",
    "_handle_quick_command",
    "_is_auto_reply_message",
    "_normalize_headers_map",
    "_send_cooldown_reply_if_allowed",
    "_send_zero_llm_onboarding_intro",
    "_strip_html_if_present",
    "extract_clean_reply_text",
    "parse_quick_command",
]
