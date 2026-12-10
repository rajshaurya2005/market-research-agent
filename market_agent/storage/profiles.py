from __future__ import annotations

import copy
import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable

from market_agent.core import resolve_facade_attr
from market_agent.core.mail_headers import extract_email_address
from market_agent.core.time_utils import utc_now_iso
from market_agent.storage.connection import (
    get_current_user_id,
    get_db_path,
    get_user_lock,
    immediate_transaction,
    normalize_user_id,
    open_db,
)
from market_agent.storage.migrations import init_db
from market_agent.storage.profile_rules import (
    EMPTY_PROFILE,
    _deep_merge,
    _validate_news_feed_url,
    _validate_profile_constraints,
    _validate_remove_path,
    _validate_update_patch,
)
from market_agent.storage.schedule_codec import _schedule_row_to_dict, _upsert_schedule_row

_PROFILE_FACADES: tuple[str, ...] = ("market_agent.config_store", "market_agent.db")
_MATCH_KEYS: tuple[str, ...] = ("id", "symbol", "name", "url")


def get_profile_path() -> Path:
    db_path_fn = resolve_facade_attr("market_agent.config_store", "get_db_path", get_db_path)
    return db_path_fn()


def _resolve_user(user_id: str | None) -> str:
    return normalize_user_id(user_id) if user_id else get_current_user_id()


def _build_default_skeleton(uid: str) -> dict[str, Any]:
    skeleton = copy.deepcopy(EMPTY_PROFILE)
    if uid == "default":
        skeleton["user"]["email"] = extract_email_address(os.getenv("EMAIL_TO", ""))
        skeleton["inbox"]["reply_to"] = extract_email_address(os.getenv("EMAIL_REPLY_TO", ""))
    return skeleton


def _load_profile_from_conn(conn: sqlite3.Connection, uid: str) -> tuple[dict[str, Any], bool]:
    row = conn.execute(
        "SELECT email, reply_to, profile_json FROM users WHERE user_id = ?",
        (uid,),
    ).fetchone()
    if row is None:
        return _build_default_skeleton(uid), False
    raw = json.loads(row["profile_json"]) if row["profile_json"] else {}
    profile = _deep_merge(EMPTY_PROFILE, raw, replace_lists=True)
    if row["email"] and not profile["user"].get("email"):
        profile["user"]["email"] = row["email"]
    if row["reply_to"] and not profile["inbox"].get("reply_to"):
        profile["inbox"]["reply_to"] = row["reply_to"]
    sched_rows = conn.execute(
        "SELECT * FROM schedules WHERE user_id = ? ORDER BY schedule_id ASC",
        (uid,),
    ).fetchall()
    profile["schedules"] = [_schedule_row_to_dict(sr) for sr in sched_rows]
    profile["inbox"]["processed_email_ids"] = []
    return profile, True


def _sync_user_schedules(conn: sqlite3.Connection, uid: str, schedules: list[Any]) -> None:
    keep_ids: set[str] = set()
    for sched in schedules:
        if isinstance(sched, dict) and sched.get("id"):
            _upsert_schedule_row(conn, uid, sched)
            keep_ids.add(str(sched["id"]).strip())
    if not keep_ids:
        conn.execute("DELETE FROM schedules WHERE user_id = ?", (uid,))
        return
    placeholders = ",".join("?" for _ in keep_ids)
    conn.execute(
        f"DELETE FROM schedules WHERE user_id = ? AND schedule_id NOT IN ({placeholders})",
        (uid, *keep_ids),
    )


def _save_profile_to_conn(conn: sqlite3.Connection, uid: str, profile: dict[str, Any]) -> None:
    now = utc_now_iso()
    clean = _deep_merge(EMPTY_PROFILE, profile, replace_lists=True)
    _validate_profile_constraints(clean)
    schedules = list(clean.pop("schedules", []) or [])
    inbox = dict(clean.get("inbox") or {})
    inbox.pop("processed_email_ids", None)
    clean["inbox"] = inbox
    user_email = extract_email_address((clean.get("user") or {}).get("email") or "")
    reply_to = extract_email_address(inbox.get("reply_to") or "")
    conn.execute(
        """
        INSERT INTO users (user_id, email, reply_to, profile_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            email = CASE WHEN excluded.email != '' THEN excluded.email ELSE users.email END,
            reply_to = CASE WHEN excluded.reply_to != '' THEN excluded.reply_to ELSE users.reply_to END,
            profile_json = excluded.profile_json,
            updated_at = excluded.updated_at
        """,
        (uid, user_email, reply_to, json.dumps(clean), now, now),
    )
    _sync_user_schedules(conn, uid, schedules)


def load_profile(
    path: Path | None = None,
    *,
    user_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    resolved_db = db_path or path
    uid = _resolve_user(user_id)
    init_db(resolved_db)
    with get_user_lock(uid), open_db(resolved_db, facades=_PROFILE_FACADES) as conn:
        profile, existed = _load_profile_from_conn(conn, uid)
        if not existed:
            with conn:
                _save_profile_to_conn(conn, uid, profile)
        return profile


def save_profile(
    profile: dict[str, Any],
    path: Path | None = None,
    *,
    user_id: str | None = None,
    db_path: Path | None = None,
) -> Path:
    resolved_db = db_path or path
    uid = _resolve_user(user_id)
    db_file = init_db(resolved_db)
    with get_user_lock(uid), open_db(resolved_db, facades=_PROFILE_FACADES) as conn, conn:
        _save_profile_to_conn(conn, uid, profile)
    return db_file


def mutate_profile(
    mutator: Callable[[dict[str, Any]], dict[str, Any] | None],
    *,
    path: Path | None = None,
    user_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    resolved_db = db_path or path
    uid = _resolve_user(user_id)
    init_db(resolved_db)
    with get_user_lock(uid), immediate_transaction(resolved_db, facades=_PROFILE_FACADES) as conn:
        current, _ = _load_profile_from_conn(conn, uid)
        result = mutator(current)
        updated = current if result is None else result
        _save_profile_to_conn(conn, uid, updated)
        final, _ = _load_profile_from_conn(conn, uid)
        return final


def update_profile_data(
    updates: dict[str, Any],
    *,
    replace_lists: bool = False,
    path: Path | None = None,
    user_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    _validate_update_patch(updates)
    resolved_db = db_path or path
    uid = _resolve_user(user_id)
    mutate_fn = resolve_facade_attr("market_agent.config_store", "mutate_profile", mutate_profile)
    return mutate_fn(
        lambda current: _deep_merge(current, updates, replace_lists=replace_lists),
        user_id=uid,
        db_path=resolved_db,
    )


def _resolve_list_parent(
    profile: dict[str, Any],
    parts: list[str],
    dot_path: str,
) -> tuple[dict[str, Any], str]:
    target: Any = profile
    for part in parts[:-1]:
        if not isinstance(target, dict) or part not in target:
            raise KeyError(f"Unknown profile path: {dot_path}")
        target = target[part]
    leaf = parts[-1]
    if not isinstance(target, dict) or not isinstance(target.get(leaf), list):
        raise ValueError(f"Profile field '{dot_path}' is not a list.")
    return target, leaf


def _item_matches_needle(item: Any, needle: str) -> bool:
    if isinstance(item, dict):
        return any(str(item.get(key, "")).strip().lower() == needle for key in _MATCH_KEYS)
    return str(item).strip().lower() == needle


def remove_profile_item(
    dot_path: str,
    value: str,
    *,
    path: Path | None = None,
    user_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    parts = _validate_remove_path(dot_path)
    resolved_db = db_path or path
    uid = _resolve_user(user_id)
    needle = value.strip().lower()
    outcome: dict[str, Any] = {}

    def _apply(profile: dict[str, Any]) -> dict[str, Any]:
        target, leaf = _resolve_list_parent(profile, parts, dot_path)
        items = target[leaf]
        new_list = [item for item in items if not _item_matches_needle(item, needle)]
        target[leaf] = new_list
        outcome.update(
            removed=len(new_list) != len(items),
            field=dot_path,
            value=value,
            remaining=new_list,
        )
        return profile

    mutate_fn = resolve_facade_attr("market_agent.config_store", "mutate_profile", mutate_profile)
    mutate_fn(_apply, user_id=uid, db_path=resolved_db)
    return outcome


__all__ = [
    "EMPTY_PROFILE",
    "_build_default_skeleton",
    "_deep_merge",
    "_load_profile_from_conn",
    "_resolve_user",
    "_save_profile_to_conn",
    "_validate_news_feed_url",
    "_validate_profile_constraints",
    "_validate_remove_path",
    "_validate_update_patch",
    "get_profile_path",
    "load_profile",
    "mutate_profile",
    "remove_profile_item",
    "save_profile",
    "update_profile_data",
]
