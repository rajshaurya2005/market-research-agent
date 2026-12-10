from __future__ import annotations

import datetime as dt
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import ValidationError

from market_agent.config_store import load_profile, mutate_profile
from market_agent.jev_guard import screen_state_mutation
from market_agent.scheduler import compute_next_run_at, format_utc_iso, parse_utc_iso
from market_agent.schemas import ScheduleUpsertInput
from market_agent.tools.context import (
    _format_validation_error,
    _sanitize_error,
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


def _apply_schedule_kind(
    sched: dict[str, Any],
    validated: ScheduleUpsertInput,
) -> str | None:
    if validated.kind == "interval":
        resolved_mins = validated.resolved_interval_minutes()
        if resolved_mins is None:
            return "Interval schedules require every_hours or every_minutes."
        sched["every_minutes"] = int(resolved_mins)
    elif validated.kind == "daily":
        sched["times"] = list(validated.times or [])
    elif validated.kind == "once":
        sched["run_at"] = validated.run_at
    return None


def _apply_alert_config(sched: dict[str, Any], validated: ScheduleUpsertInput) -> None:
    if validated.alert_only:
        sched["alert_only"] = True
    if validated.alert_thresholds is not None:
        sched["alert_thresholds"] = validated.alert_thresholds.model_dump(exclude_none=True)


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
    kind_err = _apply_schedule_kind(sched, validated)
    if kind_err:
        return None, kind_err
    scope = _build_schedule_scope(validated)
    if scope:
        sched["scope"] = scope
    _apply_alert_config(sched, validated)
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


__all__ = [
    "_apply_alert_config",
    "_apply_schedule_kind",
    "_assign_next_run",
    "_blocked_mutation_response",
    "_build_schedule_payload",
    "_build_schedule_scope",
    "_execute_upsert_schedule",
    "_persist_schedule",
    "_replace_schedule_entry",
    "_resolve_schedule_tz",
]
