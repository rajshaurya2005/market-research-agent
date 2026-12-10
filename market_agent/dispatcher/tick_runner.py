from __future__ import annotations

import contextlib
import datetime as dt
import os
import threading
import time
from typing import Any

from market_agent.config_store import load_profile
from market_agent.core import DEFAULT_USER_ID, get_schedule_lead_time_seconds
from market_agent.db import (
    mark_email_status,
    normalize_user_id,
    record_schedule_failure,
    reset_schedule_failure,
    use_user_context,
)
from market_agent.dispatcher.commands import _send_zero_llm_onboarding_intro
from market_agent.dispatcher.config import (
    _AGENT_EXECUTION_ERRORS,
    build_active_tick_prompt,
    build_onboarding_prompt,
    resolve_dispatcher_attr,
    session_id_for_user,
)
from market_agent.dispatcher.tick_research import (
    _callable_accepts_kwarg,
    execute_routed_tick,
)
from market_agent.dispatcher.tick_triage import (
    TickContext,
    build_filtered_inbox,
    enforce_inbound_quota,
    fetch_unread_inbox,
    triage_inbox_emails,
)
from market_agent.jev_guard import evidence_scope
from market_agent.scheduler import (
    format_utc_iso,
    get_due_schedules,
    mark_schedules_run,
    parse_utc_iso,
)
from market_agent.tools import (
    is_untrusted_review,
    use_dry_run,
    use_prefetched_inbox,
    use_scheduled_for,
    use_untrusted_review,
)


def _wait_for_lead_time(
    earliest_next: dt.datetime,
    now_utc: dt.datetime,
    *,
    stop_event: threading.Event | None,
) -> bool:
    if earliest_next <= now_utc:
        return True
    lead_cap = float(get_schedule_lead_time_seconds())
    delay = min((earliest_next - now_utc).total_seconds(), lead_cap)
    if delay <= 0:
        return True
    if stop_event is not None:
        return not stop_event.wait(delay)
    time.sleep(delay)
    return True


def _resolve_dry_run(dry_run: bool | None) -> bool:
    if dry_run is not None:
        return bool(dry_run)
    return os.getenv("MARKET_AGENT_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}


def _prepare_onboarding_prompt(ctx: TickContext) -> tuple[str | None, bool]:
    onboarding = ctx.profile.get("onboarding") or {}
    intro_sent_at = onboarding.get("intro_sent_at")
    if ctx.llm_emails:
        return build_onboarding_prompt(ctx.now_iso, ctx.llm_email_ids), False
    if not intro_sent_at and not ctx.fast_path_acted:
        sent = _send_zero_llm_onboarding_intro(
            ctx.uid,
            ctx.profile,
            ctx.now_iso,
            effective_dry_run=ctx.effective_dry_run,
        )
        return None, sent
    if ctx.fast_path_acted:
        return None, True
    if not ctx.quiet_idle:
        print(
            f"[tick:{ctx.uid}] Waiting for user's onboarding reply "
            f"(intro sent at {intro_sent_at}, 0 unread emails)."
        )
    return None, False


def _apply_lead_time_hold(ctx: TickContext) -> bool:
    parsed_nexts = [
        parsed
        for sched in ctx.due_schedules
        if isinstance(sched, dict) and (parsed := parse_utc_iso(sched.get("next_run_at"))) is not None
    ]
    if not parsed_nexts:
        ctx.slot_iso = ctx.now_iso
        return True

    earliest_next = min(parsed_nexts)
    ctx.slot_iso = format_utc_iso(earliest_next)
    if ctx.llm_emails or ctx.run_schedule_id or earliest_next <= ctx.now_utc:
        return True

    proceed = _wait_for_lead_time(earliest_next, ctx.now_utc, stop_event=ctx.stop_event)
    if not proceed:
        return False
    ctx.now_utc = dt.datetime.now(dt.timezone.utc)
    ctx.now_iso = ctx.now_utc.isoformat(timespec="seconds")
    return True


def _log_idle_active(ctx: TickContext) -> None:
    if ctx.quiet_idle:
        return
    active_count = sum(
        1
        for sched in (ctx.profile.get("schedules") or [])
        if isinstance(sched, dict) and sched.get("enabled", True)
    )
    print(
        f"[tick:{ctx.uid}] Idle - 0 unread replies and 0 due schedules "
        f"({active_count} active schedule(s) configured)."
    )


def _prepare_active_prompt(ctx: TickContext) -> tuple[str | None, bool]:
    ctx.due_schedules = get_due_schedules(
        ctx.profile,
        now_utc=ctx.now_utc,
        force_schedule_id=ctx.run_schedule_id,
        user_id=ctx.uid,
    )
    if ctx.run_schedule_id and not ctx.due_schedules:
        print(f"[tick:{ctx.uid}] No schedule found with id '{ctx.run_schedule_id}'.")
        return None, ctx.fast_path_acted
    if not ctx.llm_emails and not ctx.due_schedules:
        if ctx.fast_path_acted:
            return None, True
        _log_idle_active(ctx)
        return None, False
    if ctx.due_schedules and not _apply_lead_time_hold(ctx):
        return None, ctx.fast_path_acted

    prompt = build_active_tick_prompt(
        ctx.uid,
        ctx.now_iso,
        ctx.slot_iso,
        ctx.llm_emails,
        ctx.llm_email_ids,
        ctx.due_schedules,
    )
    return prompt, False


def _due_schedule_ids(ctx: TickContext) -> list[str]:
    return [str(s["id"]) for s in ctx.due_schedules if isinstance(s, dict) and s.get("id")]


def _record_due_failures(uid: str, due_ids: list[str], error_text: str) -> None:
    for sid in due_ids:
        record_schedule_failure(uid, sid, error_text)


def _execute_llm_tick(ctx: TickContext, prompt: str) -> None:
    filtered_inbox = build_filtered_inbox(ctx)
    has_untrusted = any(m.get("security_status") == "untrusted_review" for m in ctx.llm_emails)
    due_ids = _due_schedule_ids(ctx)

    prefetched_cm = resolve_dispatcher_attr("use_prefetched_inbox", use_prefetched_inbox)
    untrusted_cm = resolve_dispatcher_attr("use_untrusted_review", use_untrusted_review)
    scheduled_cm = resolve_dispatcher_attr("use_scheduled_for", use_scheduled_for)
    untrusted_check = resolve_dispatcher_attr("is_untrusted_review", is_untrusted_review)
    effective_untrusted = has_untrusted or bool(untrusted_check())

    with contextlib.ExitStack() as stack:
        if filtered_inbox is not None:
            stack.enter_context(prefetched_cm(filtered_inbox))
        stack.enter_context(untrusted_cm(effective_untrusted))
        if ctx.slot_iso is not None:
            stack.enter_context(scheduled_cm(ctx.slot_iso))
        try:
            execute_routed_tick(ctx, prompt)
        except _AGENT_EXECUTION_ERRORS as exc:
            if due_ids and not ctx.effective_dry_run:
                _record_due_failures(ctx.uid, due_ids, str(exc))
            raise


def _finalize_tick(ctx: TickContext) -> None:
    for eid in ctx.llm_email_ids:
        mark_email_status(ctx.uid, eid, "processed")

    due_ids = _due_schedule_ids(ctx)
    if due_ids and not ctx.effective_dry_run:
        mark_schedules_run(due_ids, ran_at_utc=ctx.now_utc, user_id=ctx.uid)
        for sid in due_ids:
            reset_schedule_failure(ctx.uid, sid)


def _run_tick_context(ctx: TickContext) -> bool:
    triage_inbox_emails(ctx, fetch_unread_inbox(ctx))
    enforce_inbound_quota(ctx)
    completed = bool((ctx.profile.get("onboarding") or {}).get("completed"))
    prompt, early_result = (
        _prepare_active_prompt(ctx) if completed else _prepare_onboarding_prompt(ctx)
    )
    if prompt is None:
        return early_result
    _execute_llm_tick(ctx, prompt)
    _finalize_tick(ctx)
    return True


def run_user_tick(
    user_id: str = DEFAULT_USER_ID,
    *,
    session_id: str | None = None,
    run_schedule_id: str | None = None,
    webhook_email_ids: list[str] | None = None,
    skip_inbox_poll: bool = False,
    quiet_idle: bool = False,
    stop_event: threading.Event | None = None,
    dry_run: bool | None = None,
    use_session: bool = False,
) -> bool:
    uid = normalize_user_id(user_id)
    effective_dry_run = _resolve_dry_run(dry_run)
    dry_run_cm = resolve_dispatcher_attr("use_dry_run", use_dry_run)

    with use_user_context(uid), evidence_scope(), dry_run_cm(effective_dry_run):
        now_utc = dt.datetime.now(dt.timezone.utc)
        ctx = TickContext(
            uid=uid,
            resolved_session=session_id_for_user(uid, override=session_id),
            effective_dry_run=effective_dry_run,
            use_session=use_session,
            run_schedule_id=run_schedule_id,
            webhook_email_ids=webhook_email_ids,
            skip_inbox_poll=skip_inbox_poll,
            quiet_idle=quiet_idle,
            stop_event=stop_event,
            now_utc=now_utc,
            now_iso=now_utc.isoformat(timespec="seconds"),
            profile=load_profile(user_id=uid),
        )
        return _run_tick_context(ctx)


__all__ = [
    "TickContext",
    "_callable_accepts_kwarg",
    "_wait_for_lead_time",
    "run_user_tick",
]
