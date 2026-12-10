from __future__ import annotations

import json
import sqlite3
from typing import Any

_SCHEDULE_CORE_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "label",
        "enabled",
        "kind",
        "timezone",
        "last_run_at",
        "next_run_at",
        "failure_count",
        "backoff_until",
    }
)

_UPSERT_SCHEDULE_SQL = """
INSERT INTO schedules (
    user_id, schedule_id, label, enabled, kind, timezone,
    config_json, last_run_at, next_run_at, failure_count, backoff_until
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(user_id, schedule_id) DO UPDATE SET
    label = excluded.label,
    enabled = excluded.enabled,
    kind = excluded.kind,
    timezone = excluded.timezone,
    config_json = excluded.config_json,
    last_run_at = excluded.last_run_at,
    next_run_at = excluded.next_run_at,
    failure_count = CASE WHEN ? THEN excluded.failure_count ELSE schedules.failure_count END,
    backoff_until = CASE WHEN ? THEN excluded.backoff_until ELSE schedules.backoff_until END
"""


def _extract_failure_fields(sched: dict[str, Any]) -> tuple[int, int, int, Any]:
    update_failure = int("failure_count" in sched)
    failure_val = max(0, int(sched.get("failure_count") or 0)) if update_failure else 0
    update_backoff = int("backoff_until" in sched)
    backoff_val = sched.get("backoff_until") if update_backoff else None
    return update_failure, failure_val, update_backoff, backoff_val


def _upsert_schedule_row(conn: sqlite3.Connection, user_id: str, sched: dict[str, Any]) -> None:
    sched_id = str(sched["id"]).strip()
    label = str(sched.get("label") or sched_id).strip()
    enabled = int(bool(sched.get("enabled", True)))
    kind = str(sched.get("kind") or "interval").strip().lower()
    tz_name = str(sched.get("timezone") or "UTC").strip()
    update_failure, failure_val, update_backoff, backoff_val = _extract_failure_fields(sched)
    extra = {k: v for k, v in sched.items() if k not in _SCHEDULE_CORE_FIELDS}
    conn.execute(
        _UPSERT_SCHEDULE_SQL,
        (
            user_id,
            sched_id,
            label,
            enabled,
            kind,
            tz_name,
            json.dumps(extra),
            sched.get("last_run_at"),
            sched.get("next_run_at"),
            failure_val,
            backoff_val,
            update_failure,
            update_backoff,
        ),
    )


def _schedule_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    extra = json.loads(row["config_json"]) if row["config_json"] else {}
    sched: dict[str, Any] = {
        "id": row["schedule_id"],
        "label": row["label"],
        "enabled": bool(row["enabled"]),
        "kind": row["kind"],
        "timezone": row["timezone"],
    }
    sched.update(extra)
    sched["last_run_at"] = row["last_run_at"]
    sched["next_run_at"] = row["next_run_at"]
    sched["failure_count"] = int(row["failure_count"] or 0)
    sched["backoff_until"] = row["backoff_until"]
    return sched


__all__ = [
    "_schedule_row_to_dict",
    "_upsert_schedule_row",
]
