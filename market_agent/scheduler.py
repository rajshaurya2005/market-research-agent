from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from market_agent.core.constants import (
    ALL_DAY_NUMS,
    CANONICAL_DAYS,
    DEFAULT_SCHEDULE_LEAD_TIME_SECONDS,
    MARKET_DAY_NUMS,
    MAX_DAILY_TIMES,
    MAX_SCHEDULES,
    MAX_SCHEDULES_PER_USER,
    MIN_INTERVAL_MINUTES,
    WEEKDAY_MAP,
)
from market_agent.core.time_utils import (
    format_utc_iso,
    get_min_interval_minutes,
    get_schedule_lead_time_seconds,
    normalize_days,
    parse_hhmm,
    parse_utc_iso,
    resolve_timezone as _resolve_tz,
    utc_now,
)
from market_agent.storage.profiles import mutate_profile


def _allowed_weekday_nums(days: str | list[str] | None) -> set[int]:
    norm = normalize_days(days)
    if norm == ["all"]:
        return set(ALL_DAY_NUMS)
    if norm == ["market_days"]:
        return set(MARKET_DAY_NUMS)
    return {WEEKDAY_MAP[d] for d in norm}


def _in_time_window(local_time: dt.time, start: tuple[int, int] | None, end: tuple[int, int] | None) -> bool:
    if start is None or end is None:
        return True
    start_t, end_t = dt.time(start[0], start[1]), dt.time(end[0], end[1])
    return start_t <= local_time <= end_t if start_t <= end_t else (local_time >= start_t or local_time <= end_t)


def _parse_window(schedule: dict[str, Any]) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
    start_raw = (schedule.get("window_start") or "").strip()
    end_raw = (schedule.get("window_end") or "").strip()
    win_start = parse_hhmm(start_raw) if start_raw else None
    win_end = parse_hhmm(end_raw) if end_raw else None
    if (win_start is None) != (win_end is None):
        raise ValueError("Both 'window_start' and 'window_end' must be set together (e.g. '09:00' and '17:00').")
    return win_start, win_end


def _snap_to_allowed_window(
    candidate_utc: dt.datetime, *, tz: ZoneInfo, allowed_days: set[int],
    win_start: tuple[int, int] | None, win_end: tuple[int, int] | None,
) -> dt.datetime:
    local_dt = candidate_utc.astimezone(tz)
    if local_dt.weekday() in allowed_days and _in_time_window(local_dt.time(), win_start, win_end):
        return local_dt.astimezone(dt.timezone.utc)
    start_h, start_m = win_start if win_start is not None else (0, 0)
    base_date = local_dt.date()
    if local_dt.weekday() in allowed_days and win_start is not None:
        today_start = dt.datetime(base_date.year, base_date.month, base_date.day, start_h, start_m, tzinfo=tz)
        if today_start > local_dt:
            return today_start.astimezone(dt.timezone.utc)
    for offset in range(1, 15):
        next_date = base_date + dt.timedelta(days=offset)
        if next_date.weekday() in allowed_days:
            return dt.datetime(next_date.year, next_date.month, next_date.day, start_h, start_m, tzinfo=tz).astimezone(dt.timezone.utc)
    return candidate_utc


def _compute_interval_next(
    schedule: dict[str, Any], now: dt.datetime, tz: ZoneInfo, allowed_days: set[int],
    win_start: tuple[int, int] | None, win_end: tuple[int, int] | None,
) -> str:
    every_minutes = float(schedule.get("every_minutes") or 0)
    min_interval = get_min_interval_minutes()
    if not math.isfinite(every_minutes) or every_minutes < min_interval:
        raise ValueError(f"Interval schedules require a finite 'every_minutes' >= {min_interval}.")
    snapped = _snap_to_allowed_window(
        now + dt.timedelta(minutes=every_minutes), tz=tz, allowed_days=allowed_days, win_start=win_start, win_end=win_end
    )
    return format_utc_iso(snapped)


def _parse_daily_times(schedule: dict[str, Any]) -> list[tuple[int, int]]:
    raw_times = schedule.get("times") or []
    if isinstance(raw_times, str):
        raw_times = [t.strip() for t in raw_times.split(",") if t.strip()]
    if not raw_times:
        raise ValueError("Daily schedules require at least one 'HH:MM' entry in 'times'.")
    parsed_times = sorted({parse_hhmm(t) for t in raw_times})
    if len(parsed_times) > MAX_DAILY_TIMES:
        raise ValueError(f"Daily schedules support at most {MAX_DAILY_TIMES} times.")
    return parsed_times


def _first_daily_slot_for_day(day: dt.date, parsed_times: list[tuple[int, int]], tz: ZoneInfo, now: dt.datetime) -> str | None:
    for hour, minute in parsed_times:
        cand_utc = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz).astimezone(dt.timezone.utc)
        if cand_utc > now:
            return format_utc_iso(cand_utc)
    return None


def _compute_daily_next(schedule: dict[str, Any], now: dt.datetime, tz: ZoneInfo, allowed_days: set[int]) -> str | None:
    parsed_times = _parse_daily_times(schedule)
    local_now = now.astimezone(tz)
    for offset in range(0, 15):
        day = local_now.date() + dt.timedelta(days=offset)
        if day.weekday() not in allowed_days:
            continue
        slot = _first_daily_slot_for_day(day, parsed_times, tz, now)
        if slot is not None:
            return slot
    return None


def _compute_once_next(schedule: dict[str, Any], tz: ZoneInfo) -> str | None:
    if schedule.get("last_run_at"):
        return None
    run_at_raw = (schedule.get("run_at") or "").strip()
    if not run_at_raw:
        raise ValueError("One-shot ('once') schedules require an ISO timestamp in 'run_at'.")
    parsed = dt.datetime.fromisoformat(run_at_raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return format_utc_iso(parsed.astimezone(dt.timezone.utc))


def compute_next_run_at(
    schedule: dict[str, Any], *, default_timezone: str = "UTC", after_utc: dt.datetime | None = None,
) -> str | None:
    if not schedule.get("enabled", True):
        return None
    now = utc_now(after_utc)
    kind = str(schedule.get("kind") or "").strip().lower()
    _, tz = _resolve_tz(schedule.get("timezone"), fallback=default_timezone)
    allowed_days = _allowed_weekday_nums(schedule.get("days"))
    win_start, win_end = _parse_window(schedule)
    if kind == "interval":
        return _compute_interval_next(schedule, now, tz, allowed_days, win_start, win_end)
    if kind == "daily":
        return _compute_daily_next(schedule, now, tz, allowed_days)
    if kind == "once":
        return _compute_once_next(schedule, tz)
    raise ValueError(f"Unsupported schedule kind '{kind}'. Must be 'interval', 'daily', or 'once'.")


def _is_schedule_due(
    sched: dict[str, Any], *, now: dt.datetime, due_cutoff: dt.datetime, default_tz: str, missing_next_ids: dict[str, str],
) -> bool:
    if not sched.get("enabled", True):
        return False
    backoff_dt = parse_utc_iso(sched.get("backoff_until"))
    if backoff_dt is not None and backoff_dt > now:
        return False
    next_dt = parse_utc_iso(sched.get("next_run_at"))
    if next_dt is None:
        computed = compute_next_run_at(sched, default_timezone=default_tz, after_utc=now)
        sched_id = str(sched.get("id") or "").strip()
        if computed and sched_id:
            missing_next_ids[sched_id] = computed
            sched["next_run_at"] = computed
        next_dt = parse_utc_iso(computed)
    return next_dt is not None and next_dt <= due_cutoff


def _persist_missing_next_runs(missing_next_ids: dict[str, str], *, user_id: str | None, path: Path | None) -> None:
    def _apply(current: dict[str, Any]) -> dict[str, Any]:
        for item in current.get("schedules") or []:
            if isinstance(item, dict) and item.get("id") in missing_next_ids and not item.get("next_run_at"):
                item["next_run_at"] = missing_next_ids[item["id"]]
        return current

    mutate_profile(_apply, user_id=user_id, path=path)


def _dict_schedules(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (profile.get("schedules") or []) if isinstance(s, dict)]


def _profile_timezone(profile: dict[str, Any]) -> str:
    user = profile.get("user")
    return str(user["timezone"]) if isinstance(user, dict) and user.get("timezone") else "UTC"


def _find_forced_schedules(schedules: list[dict[str, Any]], force_schedule_id: str) -> list[dict[str, Any]]:
    return [s for s in schedules if str(s.get("id") or "").strip() == force_schedule_id]


def _collect_due_schedules(
    schedules: list[dict[str, Any]], *, now: dt.datetime, due_cutoff: dt.datetime, default_tz: str,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    missing_next_ids: dict[str, str] = {}
    due = [s for s in schedules if _is_schedule_due(s, now=now, due_cutoff=due_cutoff, default_tz=default_tz, missing_next_ids=missing_next_ids)]
    return due, missing_next_ids


def get_due_schedules(
    profile: dict[str, Any], *, now_utc: dt.datetime | None = None, force_schedule_id: str | None = None,
    lead_time_seconds: int | None = None, user_id: str | None = None, path: Path | None = None,
) -> list[dict[str, Any]]:
    schedules = _dict_schedules(profile)
    if force_schedule_id:
        return _find_forced_schedules(schedules, force_schedule_id)
    now = utc_now(now_utc)
    lead = get_schedule_lead_time_seconds() if lead_time_seconds is None else max(0, int(lead_time_seconds))
    due, missing_next_ids = _collect_due_schedules(
        schedules, now=now, due_cutoff=now + dt.timedelta(seconds=lead), default_tz=_profile_timezone(profile)
    )
    if missing_next_ids:
        _persist_missing_next_runs(missing_next_ids, user_id=user_id, path=path)
    return due


def _advance_single_schedule(sched: dict[str, Any], *, ran_at: dt.datetime, ran_at_iso: str, default_tz: str) -> dict[str, Any]:
    existing_next = parse_utc_iso(sched.get("next_run_at"))
    sched["last_run_at"] = ran_at_iso
    sched["failure_count"] = 0
    sched["backoff_until"] = None
    sched.pop("last_error", None)
    sched.pop("last_error_at", None)
    if str(sched.get("kind") or "").lower() == "once":
        sched["enabled"] = False
        sched["next_run_at"] = None
        return dict(sched)
    anchor = max(ran_at, existing_next) if existing_next is not None else ran_at
    sched["next_run_at"] = compute_next_run_at(sched, default_timezone=default_tz, after_utc=anchor)
    return dict(sched)


def mark_schedules_run(
    schedule_ids: list[str], *, ran_at_utc: dt.datetime | None = None, user_id: str | None = None, path: Path | None = None,
) -> list[dict[str, Any]]:
    if not schedule_ids:
        return []
    ran_at = utc_now(ran_at_utc)
    ran_at_iso = format_utc_iso(ran_at)
    target_ids = set(schedule_ids)
    advanced: list[dict[str, Any]] = []

    def _apply(profile: dict[str, Any]) -> dict[str, Any]:
        default_tz = (profile.get("user") or {}).get("timezone") or "UTC"
        schedules = profile.get("schedules") or []
        for sched in schedules:
            if isinstance(sched, dict) and sched.get("id") in target_ids:
                advanced.append(_advance_single_schedule(sched, ran_at=ran_at, ran_at_iso=ran_at_iso, default_tz=default_tz))
        profile["schedules"] = schedules
        return profile

    mutate_profile(_apply, user_id=user_id, path=path)
    return advanced


def remove_schedule_by_id(schedule_id: str, *, user_id: str | None = None, db_path: Path | None = None) -> dict[str, Any]:
    needle = (schedule_id or "").strip().lower()
    if not needle:
        raise ValueError("schedule_id must be a non-empty string.")
    outcome: dict[str, Any] = {}

    def _apply(profile: dict[str, Any]) -> dict[str, Any]:
        schedules = list(profile.get("schedules") or [])
        kept = [item for item in schedules if not (isinstance(item, dict) and str(item.get("id") or "").strip().lower() == needle)]
        profile["schedules"] = kept
        outcome.update(removed=len(kept) != len(schedules), schedule_id=schedule_id, remaining=kept)
        return profile

    mutate_profile(_apply, user_id=user_id, db_path=db_path)
    return outcome


__all__ = [
    "DEFAULT_SCHEDULE_LEAD_TIME_SECONDS",
    "MAX_DAILY_TIMES",
    "MAX_SCHEDULES",
    "MAX_SCHEDULES_PER_USER",
    "MIN_INTERVAL_MINUTES",
    "compute_next_run_at",
    "format_utc_iso",
    "get_due_schedules",
    "get_min_interval_minutes",
    "get_schedule_lead_time_seconds",
    "mark_schedules_run",
    "normalize_days",
    "parse_hhmm",
    "parse_utc_iso",
    "remove_schedule_by_id",
]
