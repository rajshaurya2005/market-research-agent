from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from market_agent.core.constants import (
    RATE_LIMIT_PRUNE_HOURS,
    VALID_EMAIL_STATUSES,
    WEBHOOK_EVENT_PRUNE_DAYS,
)
from market_agent.core.time_utils import utc_now, utc_now_iso
from market_agent.storage.connection import immediate_transaction, normalize_user_id, open_db
from market_agent.storage.migrations import init_db


def _validate_email_status(status: str) -> str:
    clean_status = (status or "").strip().lower()
    if clean_status not in VALID_EMAIL_STATUSES:
        raise ValueError(f"Invalid email status '{status}'. Must be 'processed' or 'quarantined'.")
    return clean_status


def _validate_rate_limit_args(bucket: str, window_seconds: int) -> str:
    clean_bucket = (bucket or "").strip()
    if not clean_bucket:
        raise ValueError("bucket must be a non-empty string.")
    if window_seconds <= 0:
        raise ValueError("window_seconds must be > 0.")
    return clean_bucket


def _count_rate_limit_events(
    conn: sqlite3.Connection,
    uid: str,
    bucket: str,
    window_cutoff: str,
) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM rate_limit_events
        WHERE user_id = ? AND bucket = ? AND created_at >= ?
        """,
        (uid, bucket, window_cutoff),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def record_webhook_event(svix_id: str, event_type: str, db_path: Path | None = None) -> bool:
    clean_id = (svix_id or "").strip()
    if not clean_id:
        raise ValueError("svix_id must be a non-empty string.")
    init_db(db_path)
    now_dt = utc_now()
    now_iso = utc_now_iso(now_dt)
    prune_cutoff = utc_now_iso(now_dt - dt.timedelta(days=WEBHOOK_EVENT_PRUNE_DAYS))
    with open_db(db_path, facades=("market_agent.db",)) as conn, conn:
        conn.execute("DELETE FROM webhook_events WHERE received_at < ?", (prune_cutoff,))
        cur = conn.execute(
            "INSERT OR IGNORE INTO webhook_events (svix_id, event_type, received_at) VALUES (?, ?, ?)",
            (clean_id, event_type, now_iso),
        )
        return cur.rowcount > 0


def mark_email_status(
    user_id: str,
    email_id: str,
    status: str = "processed",
    *,
    db_path: Path | None = None,
) -> None:
    clean_email_id = (email_id or "").strip()
    if not clean_email_id:
        raise ValueError("email_id must be a non-empty string.")
    clean_status = _validate_email_status(status)
    uid = normalize_user_id(user_id)
    init_db(db_path)
    now_iso = utc_now_iso()
    with open_db(db_path, facades=("market_agent.db",)) as conn, conn:
        conn.execute(
            """
            INSERT INTO processed_emails (email_id, user_id, processed_at, status)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, email_id) DO UPDATE SET
                status = excluded.status,
                processed_at = excluded.processed_at
            """,
            (clean_email_id, uid, now_iso, clean_status),
        )


def get_processed_email_ids(
    user_id: str,
    *,
    status: str | None = None,
    db_path: Path | None = None,
) -> set[str]:
    uid = normalize_user_id(user_id)
    clean_status = _validate_email_status(status) if status is not None else None
    init_db(db_path)
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        if clean_status is not None:
            rows = conn.execute(
                "SELECT email_id FROM processed_emails WHERE user_id = ? AND status = ?",
                (uid, clean_status),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT email_id FROM processed_emails WHERE user_id = ?",
                (uid,),
            ).fetchall()
    return {str(r["email_id"]) for r in rows}


def is_email_processed(email_id: str, *, user_id: str | None = None, db_path: Path | None = None) -> bool:
    clean_email_id = (email_id or "").strip()
    if not clean_email_id:
        return False
    init_db(db_path)
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        if user_id:
            row = conn.execute(
                "SELECT 1 FROM processed_emails WHERE user_id = ? AND email_id = ?",
                (normalize_user_id(user_id), clean_email_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM processed_emails WHERE email_id = ?",
                (clean_email_id,),
            ).fetchone()
    return row is not None


def check_and_record_rate_limit(
    user_id: str,
    bucket: str,
    limit: int,
    window_seconds: int,
    *,
    db_path: Path | None = None,
    now_utc: dt.datetime | None = None,
) -> bool:
    clean_bucket = _validate_rate_limit_args(bucket, window_seconds)
    if limit <= 0:
        return False
    uid = normalize_user_id(user_id)
    init_db(db_path)
    now = utc_now(now_utc)
    now_iso = utc_now_iso(now, timespec="microseconds")
    window_cutoff = utc_now_iso(now - dt.timedelta(seconds=window_seconds), timespec="microseconds")
    prune_seconds = max(RATE_LIMIT_PRUNE_HOURS * 3600, window_seconds)
    prune_cutoff = utc_now_iso(now - dt.timedelta(seconds=prune_seconds), timespec="microseconds")
    with immediate_transaction(db_path, facades=("market_agent.db",)) as conn:
        conn.execute("DELETE FROM rate_limit_events WHERE created_at < ?", (prune_cutoff,))
        if _count_rate_limit_events(conn, uid, clean_bucket, window_cutoff) >= limit:
            return False
        conn.execute(
            "INSERT INTO rate_limit_events (user_id, bucket, created_at) VALUES (?, ?, ?)",
            (uid, clean_bucket, now_iso),
        )
        return True


def check_rate_limit(
    user_id: str,
    bucket: str,
    limit: int,
    window_seconds: int,
    *,
    db_path: Path | None = None,
    now_utc: dt.datetime | None = None,
) -> bool:
    clean_bucket = _validate_rate_limit_args(bucket, window_seconds)
    if limit <= 0:
        return False
    uid = normalize_user_id(user_id)
    init_db(db_path)
    now = utc_now(now_utc)
    window_cutoff = utc_now_iso(now - dt.timedelta(seconds=window_seconds), timespec="microseconds")
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        return _count_rate_limit_events(conn, uid, clean_bucket, window_cutoff) < limit


def record_rate_limit_event(
    user_id: str,
    bucket: str,
    *,
    db_path: Path | None = None,
    now_utc: dt.datetime | None = None,
) -> None:
    clean_bucket = (bucket or "").strip()
    if not clean_bucket:
        raise ValueError("bucket must be a non-empty string.")
    uid = normalize_user_id(user_id)
    init_db(db_path)
    now = utc_now(now_utc)
    now_iso = utc_now_iso(now, timespec="microseconds")
    prune_cutoff = utc_now_iso(now - dt.timedelta(hours=RATE_LIMIT_PRUNE_HOURS), timespec="microseconds")
    with open_db(db_path, facades=("market_agent.db",)) as conn, conn:
        conn.execute("DELETE FROM rate_limit_events WHERE created_at < ?", (prune_cutoff,))
        conn.execute(
            "INSERT INTO rate_limit_events (user_id, bucket, created_at) VALUES (?, ?, ?)",
            (uid, clean_bucket, now_iso),
        )


__all__ = [
    "check_and_record_rate_limit",
    "check_rate_limit",
    "get_processed_email_ids",
    "is_email_processed",
    "mark_email_status",
    "record_rate_limit_event",
    "record_webhook_event",
]
