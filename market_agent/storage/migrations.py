from __future__ import annotations

import copy
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from market_agent.core import resolve_facade_attr
from market_agent.core.constants import DEFAULT_USER_ID, LEGACY_YAML_PATH
from market_agent.core.mail_headers import extract_email_address
from market_agent.core.time_utils import utc_now_iso
from market_agent.storage.connection import (
    _INITIALIZED_DBS,
    _INIT_LOCK,
    _db_file_key,
    get_db_path,
    open_db,
)
from market_agent.storage.schedule_codec import _upsert_schedule_row

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    email TEXT NOT NULL DEFAULT '',
    reply_to TEXT NOT NULL DEFAULT '',
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
CREATE INDEX IF NOT EXISTS idx_users_reply_to ON users(reply_to);
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_reply_to_unique ON users(reply_to) WHERE reply_to != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_reply_to_unique ON users(email, reply_to) WHERE email != '';

CREATE TABLE IF NOT EXISTS schedules (
    user_id TEXT NOT NULL,
    schedule_id TEXT NOT NULL,
    label TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    config_json TEXT NOT NULL,
    last_run_at TEXT,
    next_run_at TEXT,
    failure_count INTEGER NOT NULL DEFAULT 0,
    backoff_until TEXT,
    PRIMARY KEY (user_id, schedule_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_schedules_due ON schedules(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS processed_emails (
    email_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processed',
    PRIMARY KEY (user_id, email_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_processed_emails_id ON processed_emails(email_id);

CREATE TABLE IF NOT EXISTS webhook_events (
    svix_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    received_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_webhook_events_received_at ON webhook_events(received_at);

CREATE TABLE IF NOT EXISTS rate_limit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    bucket TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rate_limit_lookup ON rate_limit_events(user_id, bucket, created_at);
"""


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(r["name"]) for r in rows}


def _run_migrations(conn: sqlite3.Connection) -> None:
    pe_cols = _table_columns(conn, "processed_emails")
    if "status" not in pe_cols:
        conn.execute("ALTER TABLE processed_emails ADD COLUMN status TEXT NOT NULL DEFAULT 'processed'")
    sched_cols = _table_columns(conn, "schedules")
    if "failure_count" not in sched_cols:
        conn.execute("ALTER TABLE schedules ADD COLUMN failure_count INTEGER NOT NULL DEFAULT 0")
    if "backoff_until" not in sched_cols:
        conn.execute("ALTER TABLE schedules ADD COLUMN backoff_until TEXT")


def _insert_legacy_processed_emails(conn: sqlite3.Connection, processed_ids: list[Any], now: str) -> None:
    for eid in processed_ids:
        if isinstance(eid, str) and eid.strip():
            conn.execute(
                "INSERT OR IGNORE INTO processed_emails (email_id, user_id, processed_at, status) VALUES (?, ?, ?, 'processed')",
                (eid.strip(), DEFAULT_USER_ID, now),
            )


def _insert_legacy_schedules(conn: sqlite3.Connection, schedules: list[Any]) -> None:
    for sched in schedules:
        if isinstance(sched, dict) and sched.get("id"):
            _upsert_schedule_row(conn, DEFAULT_USER_ID, sched)


def _read_legacy_yaml(yaml_path: Path) -> dict[str, Any] | None:
    try:
        raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _migrate_legacy_yaml(conn: sqlite3.Connection, yaml_path: Path) -> None:
    raw = _read_legacy_yaml(yaml_path)
    if raw is None:
        return
    now = utc_now_iso()
    user_section = raw.get("user") if isinstance(raw.get("user"), dict) else {}
    inbox_section = raw.get("inbox") if isinstance(raw.get("inbox"), dict) else {}
    user_email = extract_email_address(user_section.get("email") or os.getenv("EMAIL_TO", ""))
    reply_to = extract_email_address(inbox_section.get("reply_to") or os.getenv("EMAIL_REPLY_TO", ""))
    profile_copy = copy.deepcopy(raw)
    schedules = list(profile_copy.pop("schedules", None) or [])
    inbox = dict(inbox_section)
    processed_ids = list(inbox.pop("processed_email_ids", None) or [])
    profile_copy["inbox"] = inbox
    conn.execute(
        "INSERT OR REPLACE INTO users (user_id, email, reply_to, profile_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (DEFAULT_USER_ID, user_email, reply_to, json.dumps(profile_copy), now, now),
    )
    _insert_legacy_processed_emails(conn, processed_ids, now)
    _insert_legacy_schedules(conn, schedules)


def _resolve_legacy_yaml_path(
    conn: sqlite3.Connection,
    db_path: Path | None,
    migrate_legacy: bool,
) -> Path | None:
    if not migrate_legacy or db_path is not None:
        return None
    row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
    if not row or row["cnt"] != 0:
        return None
    yaml_path = resolve_facade_attr("market_agent.db", "LEGACY_YAML_PATH", LEGACY_YAML_PATH)
    return yaml_path if yaml_path.exists() else None


def _initialize_schema(path: Path, db_path: Path | None, migrate_legacy: bool) -> None:
    with open_db(path, facades=("market_agent.db",)) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.executescript(SCHEMA_SQL)
        with conn:
            _run_migrations(conn)
            legacy_path = _resolve_legacy_yaml_path(conn, db_path, migrate_legacy)
            if legacy_path is not None:
                _migrate_legacy_yaml(conn, legacy_path)


def init_db(db_path: Path | None = None, *, migrate_legacy: bool = True) -> Path:
    path = (db_path or get_db_path()).resolve()
    with _INIT_LOCK:
        file_key = _db_file_key(path)
        if file_key is not None and file_key in _INITIALIZED_DBS:
            return path
        _initialize_schema(path, db_path, migrate_legacy)
        new_key = _db_file_key(path)
        if new_key is not None:
            _INITIALIZED_DBS.add(new_key)
    return path


__all__ = [
    "SCHEMA_SQL",
    "_migrate_legacy_yaml",
    "_run_migrations",
    "_table_columns",
    "init_db",
]
