from __future__ import annotations

from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from market_agent.core.constants import (
    MAX_CRYPTO,
    MAX_CRYPTO_IDS,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_METALS,
    MAX_NEWS_FEEDS,
    MAX_SCHEDULES,
    MAX_SCHEDULES_PER_USER,
    MAX_SPOT_METALS,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
)
from market_agent.core.mail_headers import extract_email_address
from market_agent.storage.connection import (
    connect_db,
    get_current_user_id,
    get_db_path,
    get_user_lock,
    normalize_user_id,
)
from market_agent.storage.migrations import init_db
from market_agent.storage.profiles import (
    EMPTY_PROFILE,
    _build_default_skeleton,
    _deep_merge,
    _load_profile_from_conn,
    _resolve_user,
    _save_profile_to_conn,
    _validate_news_feed_url,
    _validate_profile_constraints,
    _validate_remove_path,
    _validate_update_patch,
    get_profile_path,
    load_profile,
    mutate_profile,
    remove_profile_item,
    save_profile,
    update_profile_data,
)
from market_agent.storage.schedule_codec import (
    _schedule_row_to_dict,
    _upsert_schedule_row,
)

__all__ = [
    "Any",
    "Callable",
    "EMPTY_PROFILE",
    "MAX_CRYPTO",
    "MAX_CRYPTO_IDS",
    "MAX_FEEDBACK_RULES",
    "MAX_FEEDS",
    "MAX_METALS",
    "MAX_NEWS_FEEDS",
    "MAX_SCHEDULES",
    "MAX_SCHEDULES_PER_USER",
    "MAX_SPOT_METALS",
    "MAX_TICKERS",
    "MAX_TOPICS",
    "MAX_URL_LENGTH",
    "Path",
    "connect_db",
    "extract_email_address",
    "get_current_user_id",
    "get_db_path",
    "get_profile_path",
    "get_user_lock",
    "init_db",
    "load_profile",
    "mutate_profile",
    "normalize_user_id",
    "remove_profile_item",
    "save_profile",
    "update_profile_data",
    "urlparse",
]
