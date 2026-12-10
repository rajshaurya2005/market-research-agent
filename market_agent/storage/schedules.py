from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any

from market_agent.core import resolve_facade_attr
from market_agent.core.constants import SCHEDULE_BACKOFF_MINUTES
from market_agent.core.time_utils import (
    get_schedule_lead_time_seconds,
    parse_utc_iso_strict,
    utc_now,
    utc_now_iso,
)
from market_agent.storage.connection import (
    get_user_lock,
    immediate_transaction,
    normalize_user_id,
    open_db,
)
from market_agent.storage.migrations import init_db
from market_agent.storage.schedule_codec import _schedule_row_to_dict, _upsert_schedule_row


def _compute_backoff_minutes(failure_count: int) -> int:
    idx = max(0, min(failure_count - 1, len(SCHEDULE_BACKOFF_MINUTES) - 1))
    return SCHEDULE_BACKOFF_MINUTES[idx]


def _require_schedule_id(schedule_id: str) -> str:
    sid = (schedule_id or "").strip()
    if not sid:
        raise ValueError("schedule_id must be a non-empty string.")
    return sid


def _apply_schedule_failure(
    conn: sqlite3.Connection,
    uid: str,
    sid: str,
    clean_err: str,
    now: dt.datetime,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT failure_count, config_json FROM schedules WHERE user_id = ? AND schedule_id = ?",
        (uid, sid),
    ).fetchone()
    if row is None:
        return None
    new_count = int(row["failure_count"] or 0) + 1
    backoff_mins = _compute_backoff_minutes(new_count)
    backoff_iso = utc_now_iso(now + dt.timedelta(minutes=backoff_mins))
    extra = json.loads(row["config_json"]) if row["config_json"] else {}
    if clean_err:
        extra["last_error"] = clean_err
    extra["last_error_at"] = utc_now_iso(now)
    conn.execute(
        """
        UPDATE schedules
        SET failure_count = ?, backoff_until = ?, config_json = ?
        WHERE user_id = ? AND schedule_id = ?
        """,
        (new_count, backoff_iso, json.dumps(extra), uid, sid),
    )
    return {
        "user_id": uid,
        "schedule_id": sid,
        "failure_count": new_count,
        "backoff_minutes": backoff_mins,
        "backoff_until": backoff_iso,
        "last_error": clean_err,
    }


def record_schedule_failure(
    user_id: str,
    schedule_id: str,
    error_msg: str = "",
    *,
    db_path: Path | None = None,
    now_utc: dt.datetime | None = None,
) -> dict[str, Any] | None:
    sid = _require_schedule_id(schedule_id)
    uid = normalize_user_id(user_id)
    init_db(db_path)
    now = utc_now(now_utc)
    clean_err = (error_msg or "").strip()[:500]
    with get_user_lock(uid), immediate_transaction(db_path, facades=("market_agent.db",)) as conn:
        return _apply_schedule_failure(conn, uid, sid, clean_err, now)


def _clear_schedule_failure(conn: sqlite3.Connection, uid: str, sid: str) -> bool:
    row = conn.execute(
        "SELECT config_json FROM schedules WHERE user_id = ? AND schedule_id = ?",
        (uid, sid),
    ).fetchone()
    if row is None:
        return False
    extra = json.loads(row["config_json"]) if row["config_json"] else {}
    extra.pop("last_error", None)
    extra.pop("last_error_at", None)
    conn.execute(
        """
        UPDATE schedules
        SET failure_count = 0, backoff_until = NULL, config_json = ?
        WHERE user_id = ? AND schedule_id = ?
        """,
        (json.dumps(extra), uid, sid),
    )
    return True


def reset_schedule_failure(
    user_id: str,
    schedule_id: str,
    *,
    db_path: Path | None = None,
) -> bool:
    sid = _require_schedule_id(schedule_id)
    uid = normalize_user_id(user_id)
    init_db(db_path)
    with get_user_lock(uid), immediate_transaction(db_path, facades=("market_agent.db",)) as conn:
        return _clear_schedule_failure(conn, uid, sid)


def query_due_schedule_users(
    now_iso: str,
    db_path: Path | None = None,
    *,
    lead_time_seconds: int | None = None,
) -> list[str]:
    now_dt = parse_utc_iso_strict(now_iso)
    lead_fn = resolve_facade_attr(
        "market_agent.db",
        "get_schedule_lead_time_seconds",
        get_schedule_lead_time_seconds,
    )
    lead = lead_fn() if lead_time_seconds is None else max(0, int(lead_time_seconds))
    actual_now_iso = utc_now_iso(now_dt)
    effective_now_iso = utc_now_iso(now_dt + dt.timedelta(seconds=lead))
    init_db(db_path)
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT user_id
            FROM schedules
            WHERE enabled = 1
              AND next_run_at IS NOT NULL
              AND next_run_at <= ?
              AND (backoff_until IS NULL OR backoff_until = '' OR backoff_until <= ?)
            """,
            (effective_now_iso, actual_now_iso),
        ).fetchall()
    return [str(r["user_id"]) for r in rows]


__all__ = [
    "_compute_backoff_minutes",
    "_schedule_row_to_dict",
    "_upsert_schedule_row",
    "query_due_schedule_users",
    "record_schedule_failure",
    "reset_schedule_failure",
]
