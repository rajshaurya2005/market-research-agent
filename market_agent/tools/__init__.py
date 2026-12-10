from __future__ import annotations

import contextlib
import contextvars
import copy
import datetime as dt
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import feedparser
import httpx
import requests
import resend
import yfinance as yf
from dotenv import load_dotenv
from pydantic import ValidationError
from resend.exceptions import ResendError
from strands import tool
from tavily import TavilyClient
from tavily.errors import (
    BadRequestError,
    ForbiddenError,
    InvalidAPIKeyError,
    KeylessUnsupportedEndpointError,
    MissingAPIKeyError,
    TimeoutError as TavilyTimeoutError,
    UsageLimitExceededError,
)

load_dotenv()

from market_agent.config_store import (
    get_profile_path,
    load_profile,
    mutate_profile,
    remove_profile_item,
    update_profile_data,
)
from market_agent.db import (
    DEFAULT_USER_ID,
    OUTBOUND_DAILY_LIMIT,
    WEB_SEARCH_DAILY_LIMIT,
    check_and_record_rate_limit,
    extract_email_address,
    get_current_user_id,
    get_processed_email_ids,
    mark_email_status,
    normalize_user_id,
    use_user_context,
)
from market_agent.email_renderer import (
    DEFAULT_AGENT_NAME,
    render_structured_email,
    sanitize_subject,
    validate_rendered_html,
)
from market_agent.jev_guard import (
    INBOUND_BODY_MAX_CHARS,
    SEARCH_CONTENT_MAX_CHARS,
    SEARCH_TITLE_MAX_CHARS,
    contains_sensitive_leak,
    extract_evidence_urls,
    get_evidence,
    guard_mode,
    record_evidence,
    sanitize_search_query,
    screen_external_items,
    screen_inbound_email,
    screen_outbound_email,
    screen_search_results,
    screen_state_mutation,
    scrub_sensitive_text,
)
from market_agent.net_safety import (
    ResponseTooLargeError,
    UnsafeURLError,
    safe_fetch_bytes,
    sanitize_result_url,
    validate_spot_metal_code,
)
from market_agent.scheduler import (
    compute_next_run_at,
    format_utc_iso,
    parse_utc_iso,
    remove_schedule_by_id,
)
from market_agent.schemas import (
    CryptoPulseInput,
    MarketSnapshotInput,
    OutboundEmailContent,
    ProfileUpdatePatch,
    RemoveProfileItemInput,
    ScheduleUpsertInput,
    TickerNewsInput,
    TopicNewsInput,
    WebSearchInput,
)
from market_agent.tools.context import (
    HTTP_HEADERS,
    _AUTH_RESULTS_FAIL_RE,
    _CONFIGURED_RESEND_KEY,
    _DRY_RUN_CTX,
    _HEADER_CTRL_RE,
    _MAX_ERROR_CHARS,
    _MAX_THREAD_REFERENCES,
    _PREFETCHED_INBOX_CTX,
    _RATE_LIMIT_DAY_SECONDS,
    _RECEIVED_SPF_FAIL_RE,
    _REPLY_PREFIX_RE,
    _RESEND_LOCK,
    _SCHEDULED_FOR_CTX,
    _SLUG_RE,
    _UNTRUSTED_REVIEW_CTX,
    _WEB_SEARCH_TIMEOUT_SECONDS,
    _YFINANCE_LOCK,
    _ensure_resend_api_key,
    _format_validation_error,
    _is_server_mode,
    _sanitize_error,
    _sanitize_profile_for_llm,
    get_scheduled_for,
    is_dry_run,
    is_untrusted_review,
    use_dry_run,
    use_prefetched_inbox,
    use_scheduled_for,
    use_untrusted_review,
)
from market_agent.tools.inbound_filters import (
    _belongs_to_user,
    _combine_recipients,
    _has_failed_email_auth,
    _is_auto_reply,
    _normalize_headers_map,
)
from market_agent.tools.inbound_mail import (
    check_inbox,
    fetch_and_screen_inbox,
    mark_emails_processed,
)
from market_agent.tools.mail_delivery import (
    _dispatch_validated_email,
    _fetch_sent_message_id,
    _resolve_recipient_and_thread,
    _write_email_preview,
)
from market_agent.tools.market_data import (
    _fetch_spot_metal,
    get_crypto_pulse,
    get_market_snapshot,
)
from market_agent.tools.news import (
    get_ticker_news,
    get_topic_news,
)
from market_agent.tools.outbound_mail import (
    send_deterministic_email,
    send_email,
)
from market_agent.tools.profile_schedules import (
    read_profile,
    remove_from_profile,
    remove_schedule,
    update_profile,
    upsert_schedule,
)
from market_agent.tools.search import (
    _load_tavily_api_key,
    _search_error_response,
    web_search,
)
from market_agent.tools.threading_utils import (
    _normalize_references,
    _record_thread_message,
    _sanitize_header_id,
    _strip_reply_prefix,
)

ALL_AGENT_TOOLS = [
    read_profile,
    update_profile,
    remove_from_profile,
    upsert_schedule,
    remove_schedule,
    get_market_snapshot,
    get_topic_news,
    get_ticker_news,
    get_crypto_pulse,
    web_search,
    send_email,
    check_inbox,
    mark_emails_processed,
]

__all__ = [
    "ALL_AGENT_TOOLS",
    "HTTP_HEADERS",
    "check_inbox",
    "fetch_and_screen_inbox",
    "get_crypto_pulse",
    "get_market_snapshot",
    "get_scheduled_for",
    "get_ticker_news",
    "get_topic_news",
    "is_dry_run",
    "is_untrusted_review",
    "mark_emails_processed",
    "read_profile",
    "remove_from_profile",
    "remove_schedule",
    "send_deterministic_email",
    "send_email",
    "update_profile",
    "upsert_schedule",
    "use_dry_run",
    "use_prefetched_inbox",
    "use_scheduled_for",
    "use_untrusted_review",
    "web_search",
]
