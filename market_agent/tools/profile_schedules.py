from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError
from strands import tool

from market_agent.config_store import (
    load_profile,
    mutate_profile,
    remove_profile_item,
    update_profile_data,
)
from market_agent.db import get_current_user_id
from market_agent.jev_guard import screen_state_mutation
from market_agent.scheduler import (
    compute_next_run_at,
    format_utc_iso,
    parse_utc_iso,
    remove_schedule_by_id,
)
from market_agent.schemas import (
    ProfileUpdatePatch,
    RemoveProfileItemInput,
    ScheduleUpsertInput,
)
from market_agent.tools.context import (
    _SLUG_RE,
    _format_validation_error,
    _sanitize_error,
    _sanitize_profile_for_llm,
    resolve_tool_attr,
)


def _blocked_mutation_response(decision: Any) -> dict[str, Any]:
    return {
        "status": "blocked",
        "reason": decision.reason,
        "violations": decision.violations,
        "scores": decision.scores,
        "error": _sanitize_error(decision.error) if decision.error else None,
    }


def _build_schedule_scope(validated: ScheduleUpsertInput) -> dict[str, Any]:
    scope: dict[str, Any] = {}
    for field_name in ("tickers", "crypto_ids", "spot_metals", "topics"):
        items = getattr(validated, field_name)
        if items:
            scope[field_name] = list(items)
    if validated.instructions:
        scope["instructions"] = validated.instructions
    return scope


def _build_schedule_payload(
    validated: ScheduleUpsertInput,
    tz_name: str,
) -> tuple[dict[str, Any] | None, str | None]:
    sched: dict[str, Any] = {
        "id": validated.schedule_id,
        "label": validated.label,
        "enabled": bool(validated.enabled),
        "kind": validated.kind,
        "timezone": tz_name,
        "days": list(validated.days or ["all"]),
    }
    if validated.window_start and validated.window_end:
        sched["window_start"] = validated.window_start
        sched["window_end"] = validated.window_end
    if validated.kind == "interval":
        resolved_mins = validated.resolved_interval_minutes()
        if resolved_mins is None:
            return None, "Interval schedules require every_hours or every_minutes."
        sched["every_minutes"] = int(resolved_mins)
    elif validated.kind == "daily":
        sched["times"] = list(validated.times or [])
    elif validated.kind == "once":
        sched["run_at"] = validated.run_at
    scope = _build_schedule_scope(validated)
    if scope:
        sched["scope"] = scope
    return sched, None


def _replace_schedule_entry(
    current: dict[str, Any],
    sched: dict[str, Any],
    schedule_id: str,
) -> dict[str, Any]:
    schedules = list(current.get("schedules") or [])
    for idx, existing in enumerate(schedules):
        if isinstance(existing, dict) and existing.get("id") == schedule_id:
            if existing.get("last_run_at") and sched.get("last_run_at") is None:
                sched["last_run_at"] = existing["last_run_at"]
            schedules[idx] = sched
            current["schedules"] = schedules
            return current
    schedules.append(sched)
    current["schedules"] = schedules
    return current


def _assign_next_run(
    sched: dict[str, Any],
    validated: ScheduleUpsertInput,
    default_tz: str,
) -> str | None:
    try:
        now_utc = dt.datetime.now(dt.timezone.utc)
        sched["last_run_at"] = None
        if validated.enabled and validated.kind == "interval" and validated.start_immediately:
            sched["next_run_at"] = format_utc_iso(now_utc)
        else:
            compute_fn = resolve_tool_attr("compute_next_run_at", compute_next_run_at)
            sched["next_run_at"] = compute_fn(sched, default_timezone=default_tz, after_utc=now_utc)
    except ValueError as exc:
        return _sanitize_error(exc)
    return None


def _resolve_schedule_tz(tz_override: str | None) -> tuple[str, str, ZoneInfo | None, str | None]:
    profile = resolve_tool_attr("load_profile", load_profile)()
    default_tz = (profile.get("user") or {}).get("timezone") or "UTC"
    tz_name = tz_override or default_tz
    try:
        return default_tz, tz_name, ZoneInfo(tz_name), None
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return (
            default_tz,
            tz_name,
            None,
            f"Unknown IANA timezone '{tz_name}'. Use e.g. 'Asia/Kolkata', 'America/New_York', or 'UTC'.",
        )


def _persist_schedule(
    sched: dict[str, Any],
    validated: ScheduleUpsertInput,
    default_tz: str,
    tz_obj: ZoneInfo,
) -> dict[str, Any]:
    next_err = _assign_next_run(sched, validated, default_tz)
    if next_err:
        return {"status": "error", "error": next_err}
    try:
        resolve_tool_attr("mutate_profile", mutate_profile)(
            lambda cur: _replace_schedule_entry(cur, sched, validated.schedule_id)
        )
    except (ValueError, sqlite3.Error) as exc:
        return {"status": "error", "error": _sanitize_error(exc)}
    next_dt = parse_utc_iso(sched.get("next_run_at"))
    next_local = next_dt.astimezone(tz_obj).isoformat(timespec="seconds") if next_dt else None
    return {"status": "saved", "schedule": sched, "next_run_local": next_local}


def _execute_upsert_schedule(raw_payload: dict[str, Any]) -> dict[str, Any]:
    try:
        validated = ScheduleUpsertInput.model_validate(raw_payload)
    except ValidationError as exc:
        return {"status": "error", "error": _format_validation_error(exc)}
    default_tz, tz_name, tz_obj, tz_err = _resolve_schedule_tz(validated.timezone)
    if tz_err or tz_obj is None:
        return {"status": "error", "error": tz_err or "Unknown timezone."}
    sched, build_err = _build_schedule_payload(validated, tz_name)
    if build_err or sched is None:
        return {"status": "error", "error": build_err or "Invalid schedule."}
    decision = resolve_tool_attr("screen_state_mutation", screen_state_mutation)({"schedules": [sched]})
    if decision.action != "allow":
        return _blocked_mutation_response(decision)
    return _persist_schedule(sched, validated, default_tz, tz_obj)


@tool
def read_profile() -> dict[str, Any]:
    """Read the active user's isolated profile configuration from SQLite.

    Always call this at the start of a run to inspect the agent's name, onboarding state,
    user strategy, tracked tickers/crypto/metals/topics, active schedules, briefing preferences,
    and feedback rules.
    """
    uid = resolve_tool_attr("get_current_user_id", get_current_user_id)()
    profile = resolve_tool_attr("load_profile", load_profile)()
    return {"user_id": uid, "profile": _sanitize_profile_for_llm(profile)}


@tool
def update_profile(updates: dict[str, Any], replace_lists: bool = False) -> dict[str, Any]:
    """Update the active user's SQLite profile configuration.

    Store only distilled, essential preferences, tracking targets, strategy settings,
    and concise feedback rules — never raw chat history or full email transcripts.

    Args:
        updates: Partial dictionary matching the profile schema (e.g.
            {"agent": {"name": "Atlas"}, "onboarding": {"completed": True},
             "strategy": {"styles": ["swing trading"]},
             "tracking": {"tickers": [{"symbol": "GC=F", "label": "Gold Futures", "category": "commodities"}]},
             "feedback_rules": ["Keep briefings under 300 words"]}).
        replace_lists: When False (default), list fields are merged and deduplicated.
            Set True to replace list fields in `updates` outright.
    """
    if not isinstance(updates, dict):
        return {"status": "error", "error": "updates must be a dictionary."}
    try:
        validated = ProfileUpdatePatch.model_validate(updates)
    except ValidationError as exc:
        return {"status": "error", "error": _format_validation_error(exc)}
    clean_updates = validated.model_dump(exclude_unset=True)
    decision = resolve_tool_attr("screen_state_mutation", screen_state_mutation)(clean_updates)
    if decision.action != "allow":
        return _blocked_mutation_response(decision)
    try:
        updated = resolve_tool_attr("update_profile_data", update_profile_data)(
            clean_updates, replace_lists=bool(replace_lists)
        )
    except (ValueError, sqlite3.Error) as exc:
        return {"status": "error", "error": _sanitize_error(exc)}
    return {"status": "updated", "profile": _sanitize_profile_for_llm(updated)}


@tool
def remove_from_profile(field_path: str, value: str) -> dict[str, Any]:
    """Remove an item from a list field in the user's SQLite profile configuration.

    Args:
        field_path: Dot-separated path to a removable list field, e.g. "tracking.tickers",
            "tracking.crypto_ids", "tracking.spot_metals", "tracking.topics",
            "tracking.news_feeds", "strategy.styles", "briefing.format_preferences",
            "briefing.include_sections", or "feedback_rules".
        value: Value to remove (for ticker/feed dicts, matches symbol, name, or url).
    """
    try:
        validated = RemoveProfileItemInput.model_validate({"field_path": field_path, "value": value})
    except ValidationError as exc:
        return {"status": "error", "error": _format_validation_error(exc)}
    try:
        return resolve_tool_attr("remove_profile_item", remove_profile_item)(
            validated.field_path, validated.value
        )
    except (KeyError, ValueError, sqlite3.Error) as exc:
        return {"status": "error", "error": _sanitize_error(exc)}


@tool
def upsert_schedule(
    schedule_id: str,
    label: str,
    kind: str,
    every_hours: float | None = None,
    every_minutes: int | None = None,
    times: list[str] | None = None,
    run_at: str | None = None,
    days: list[str] | str | None = None,
    window_start: str | None = None,
    window_end: str | None = None,
    timezone: str | None = None,
    tickers: list[str] | None = None,
    crypto_ids: list[str] | None = None,
    spot_metals: list[str] | None = None,
    topics: list[str] | None = None,
    instructions: str = "",
    enabled: bool = True,
    start_immediately: bool = False,
) -> dict[str, Any]:
    """Create or update a deterministic timer/tracker in the user's SQLite profile.

    Use this whenever the user asks for recurring or one-shot timers (e.g. every 2h, 10h, 15h,
    market days only, specific times in their timezone, or separate timers for specific topics/tickers),
    or when you want to set your own follow-up reminder/tracker.

    Args:
        schedule_id: Short unique slug (e.g. "gold-2h", "anthropic-3h", "market-open-briefing").
        label: Human-readable title for this timer/tracker.
        kind: One of "interval" (every N hours/minutes), "daily" (at wall-clock HH:MM times), or "once" (one-shot reminder).
        every_hours: For kind="interval", interval in hours (e.g. 2, 3, 10, 15, or 0.5).
        every_minutes: For kind="interval", alternative interval in minutes (overrides every_hours if set).
        times: For kind="daily", list of 24-hour "HH:MM" times in the schedule timezone (e.g. ["09:30", "16:00"]).
        run_at: For kind="once", ISO 8601 datetime string (if naive, interpreted in the schedule timezone).
        days: Day filter: "all" (default), "market_days" / "weekdays" (Mon-Fri), or list like ["mon", "wed", "fri"].
        window_start: Optional active window start "HH:MM" in schedule timezone (e.g. "09:00"). Requires window_end.
        window_end: Optional active window end "HH:MM" in schedule timezone (e.g. "17:00"). Requires window_start.
        timezone: Optional IANA timezone override (e.g. "Asia/Kolkata", "America/New_York"). Defaults to user.timezone.
        tickers: Optional list of ticker symbols scoped to this timer (omit all scope lists to cover the full profile).
        crypto_ids: Optional list of CoinGecko coin IDs scoped to this timer.
        spot_metals: Optional list of spot metal codes scoped to this timer (e.g. ["XAU"]).
        topics: Optional list of news topics scoped to this timer (e.g. ["Anthropic", "gold price drivers"]).
        instructions: Specific research/reporting instructions for when this timer fires.
        enabled: Whether the timer is active (default True; set False to pause).
        start_immediately: For interval timers, if True sets next_run_at to now instead of now + interval.
    """
    raw_kind = kind.strip().lower() if isinstance(kind, str) else kind
    return _execute_upsert_schedule(
        {
            "schedule_id": schedule_id,
            "label": label,
            "kind": raw_kind,
            "every_hours": every_hours,
            "every_minutes": every_minutes,
            "times": times,
            "run_at": run_at,
            "days": days,
            "window_start": window_start,
            "window_end": window_end,
            "timezone": timezone,
            "tickers": tickers,
            "crypto_ids": crypto_ids,
            "spot_metals": spot_metals,
            "topics": topics,
            "instructions": instructions if instructions is not None else "",
            "enabled": enabled,
            "start_immediately": start_immediately,
        }
    )


@tool
def remove_schedule(schedule_id: str) -> dict[str, Any]:
    """Delete a scheduled timer/tracker from the user's SQLite profile by its `id`.

    Args:
        schedule_id: The unique schedule ID to remove (e.g. "gold-2h").
    """
    if not isinstance(schedule_id, str):
        return {"status": "error", "error": "schedule_id must be a non-empty slug."}
    clean_id = schedule_id.strip().lower()
    if not _SLUG_RE.fullmatch(clean_id):
        return {"status": "error", "error": f"Invalid schedule_id '{schedule_id}'."}
    try:
        return resolve_tool_attr("remove_schedule_by_id", remove_schedule_by_id)(clean_id)
    except (ValueError, sqlite3.Error) as exc:
        return {"status": "error", "error": _sanitize_error(exc)}
