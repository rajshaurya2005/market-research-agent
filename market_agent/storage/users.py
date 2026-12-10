from __future__ import annotations

import copy
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from market_agent.core.constants import DEFAULT_USER_ID
from market_agent.core.mail_headers import extract_email_address
from market_agent.storage.connection import get_user_lock, normalize_user_id, open_db
from market_agent.storage.migrations import _migrate_legacy_yaml, init_db
from market_agent.storage.profiles import EMPTY_PROFILE, load_profile, save_profile


def _resolve_default_reply_to(clean_id: str, clean_reply_to: str) -> str:
    if clean_reply_to:
        return clean_reply_to
    base_reply = extract_email_address(os.getenv("EMAIL_REPLY_TO", ""))
    if "@" not in base_reply:
        return ""
    domain = base_reply.split("@", 1)[1]
    return f"{clean_id}@{domain}" if clean_id != DEFAULT_USER_ID else base_reply


def _build_user_profile(
    clean_id: str,
    clean_email: str,
    clean_reply_to: str,
    timezone: str,
    db_path: Path | None,
    existed: bool,
) -> dict[str, Any]:
    if not existed:
        profile = copy.deepcopy(EMPTY_PROFILE)
        profile["user"]["email"] = clean_email
        profile["user"]["timezone"] = timezone or "UTC"
        profile["inbox"]["reply_to"] = clean_reply_to
        return profile
    profile = load_profile(user_id=clean_id, db_path=db_path)
    if clean_email:
        profile["user"]["email"] = clean_email
    if clean_reply_to:
        profile["inbox"]["reply_to"] = clean_reply_to
    if timezone:
        profile["user"]["timezone"] = timezone
    return profile


def _persist_user_profile(profile: dict[str, Any], clean_id: str, db_path: Path | None) -> None:
    try:
        save_profile(profile, user_id=clean_id, db_path=db_path)
    except sqlite3.IntegrityError as exc:
        raise ValueError(
            f"Cannot save user '{clean_id}': email/reply_to conflicts with an existing user."
        ) from exc


def create_user(
    user_id: str,
    *,
    email: str = "",
    reply_to: str = "",
    timezone: str = "UTC",
    db_path: Path | None = None,
) -> dict[str, Any]:
    clean_id = normalize_user_id(user_id)
    clean_email = extract_email_address(email)
    clean_reply_to = _resolve_default_reply_to(clean_id, extract_email_address(reply_to))
    init_db(db_path)
    with get_user_lock(clean_id):
        with open_db(db_path, facades=("market_agent.db",)) as conn:
            existing = conn.execute("SELECT user_id FROM users WHERE user_id = ?", (clean_id,)).fetchone()
        profile = _build_user_profile(
            clean_id,
            clean_email,
            clean_reply_to,
            timezone,
            db_path,
            existing is not None,
        )
        _persist_user_profile(profile, clean_id, db_path)
        return {
            "user_id": clean_id,
            "email": profile["user"]["email"],
            "reply_to": profile["inbox"]["reply_to"],
            "timezone": profile["user"]["timezone"],
        }


def _user_row_to_summary(row: sqlite3.Row) -> dict[str, Any]:
    pdata = json.loads(row["profile_json"]) if row["profile_json"] else {}
    onboarding = pdata.get("onboarding") or {}
    return {
        "user_id": row["user_id"],
        "email": row["email"],
        "reply_to": row["reply_to"],
        "agent_name": (pdata.get("agent") or {}).get("name") or "",
        "timezone": (pdata.get("user") or {}).get("timezone") or "UTC",
        "onboarding_completed": bool(onboarding.get("completed")),
        "intro_sent_at": onboarding.get("intro_sent_at"),
        "active_schedules": int(row["active_schedules"]),
    }


def list_users(db_path: Path | None = None) -> list[dict[str, Any]]:
    init_db(db_path)
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        rows = conn.execute(
            """
            SELECT u.user_id, u.email, u.reply_to, u.profile_json, u.created_at, u.updated_at,
                   (SELECT COUNT(*) FROM schedules s WHERE s.user_id = u.user_id AND s.enabled = 1) AS active_schedules
            FROM users u
            ORDER BY u.created_at ASC, u.user_id ASC
            """
        ).fetchall()
    return [_user_row_to_summary(row) for row in rows]


def _dedupe_addresses(raw_addresses: list[str] | None) -> list[str]:
    return list(
        dict.fromkeys(
            addr
            for raw in (raw_addresses or [])
            if (addr := extract_email_address(raw))
        )
    )


def resolve_user_for_inbound(
    *,
    to_addresses: list[str] | None = None,
    from_address: str = "",
    db_path: Path | None = None,
) -> str | None:
    to_list = _dedupe_addresses(to_addresses)
    sender = extract_email_address(from_address)
    if not to_list or not sender:
        return None
    init_db(db_path)
    with open_db(db_path, facades=("market_agent.db",)) as conn:
        for addr in to_list:
            row = conn.execute(
                "SELECT user_id FROM users WHERE reply_to = ? AND email = ?",
                (addr, sender),
            ).fetchone()
            if row:
                return str(row["user_id"])
    return None


__all__ = [
    "_migrate_legacy_yaml",
    "create_user",
    "list_users",
    "resolve_user_for_inbound",
]
