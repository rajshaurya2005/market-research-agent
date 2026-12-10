from __future__ import annotations

from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any, Iterator

from market_agent.core.constants import (
    COOLDOWN_REPLY_HOURLY_LIMIT,
    DEFAULT_DB_PATH,
    DEFAULT_SCHEDULE_LEAD_TIME_SECONDS,
    DEFAULT_USER_ID,
    INBOUND_DAILY_LIMIT,
    INBOUND_HOURLY_LIMIT,
    LEGACY_YAML_PATH,
    OUTBOUND_DAILY_LIMIT,
    RATE_LIMIT_PRUNE_HOURS,
    SCHEDULE_BACKOFF_MINUTES,
    VALID_EMAIL_STATUSES,
    WEBHOOK_EVENT_PRUNE_DAYS,
    WEB_SEARCH_DAILY_LIMIT,
)
from market_agent.core.mail_headers import extract_email_address
from market_agent.core.time_utils import (
    get_schedule_lead_time_seconds,
    parse_utc_iso_strict as _parse_utc_iso_strict,
    utc_now_iso as _utc_now_iso,
)
from market_agent.storage.connection import (
    _CURRENT_USER_ID,
    _INITIALIZED_DBS,
    _INIT_LOCK,
    _USER_LOCKS,
    _USER_LOCKS_GUARD,
    _db_file_key,
    connect_db,
    get_current_user_id,
    get_db_path,
    get_user_lock,
    normalize_user_id,
    use_user_context,
)
from market_agent.storage.events import (
    check_and_record_rate_limit,
    check_rate_limit,
    get_processed_email_ids,
    is_email_processed,
    mark_email_status,
    record_rate_limit_event,
    record_webhook_event,
)
from market_agent.storage.migrations import (
    SCHEMA_SQL,
    _migrate_legacy_yaml,
    _run_migrations,
    _table_columns,
    init_db,
)
from market_agent.storage.schedules import (
    _compute_backoff_minutes,
    _schedule_row_to_dict,
    _upsert_schedule_row,
    query_due_schedule_users,
    record_schedule_failure,
    reset_schedule_failure,
)
from market_agent.storage.users import (
    create_user,
    list_users,
    resolve_user_for_inbound,
)

__all__ = [
    "Any",
    "COOLDOWN_REPLY_HOURLY_LIMIT",
    "DEFAULT_DB_PATH",
    "DEFAULT_SCHEDULE_LEAD_TIME_SECONDS",
    "DEFAULT_USER_ID",
    "INBOUND_DAILY_LIMIT",
    "INBOUND_HOURLY_LIMIT",
    "Iterator",
    "LEGACY_YAML_PATH",
    "OUTBOUND_DAILY_LIMIT",
    "Path",
    "RATE_LIMIT_PRUNE_HOURS",
    "SCHEDULE_BACKOFF_MINUTES",
    "SCHEMA_SQL",
    "VALID_EMAIL_STATUSES",
    "WEBHOOK_EVENT_PRUNE_DAYS",
    "WEB_SEARCH_DAILY_LIMIT",
    "check_and_record_rate_limit",
    "check_rate_limit",
    "connect_db",
    "create_user",
    "extract_email_address",
    "get_current_user_id",
    "get_db_path",
    "get_processed_email_ids",
    "get_schedule_lead_time_seconds",
    "get_user_lock",
    "getaddresses",
    "init_db",
    "is_email_processed",
    "list_users",
    "mark_email_status",
    "normalize_user_id",
    "parseaddr",
    "query_due_schedule_users",
    "record_rate_limit_event",
    "record_schedule_failure",
    "record_webhook_event",
    "reset_schedule_failure",
    "resolve_user_for_inbound",
    "use_user_context",
]
