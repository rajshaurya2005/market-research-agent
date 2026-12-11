from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import html as html_mod
import inspect
import json
import os
import re
import sqlite3
import threading
import time
import traceback
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from typing import Any, Callable, Iterator

import httpx
from resend.exceptions import ResendError
from strands.hooks import (
    AfterToolCallEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)
from strands.types import exceptions as strands_exceptions
from strands_harness import create_harness
from typesafe_sdk import TypeSafeError

try:
    from strands.models.gemini import GeminiModel
except ImportError:
    GeminiModel = None

from market_agent.config_store import load_profile, mutate_profile
from market_agent.db import (
    COOLDOWN_REPLY_HOURLY_LIMIT,
    DEFAULT_USER_ID,
    INBOUND_DAILY_LIMIT,
    INBOUND_HOURLY_LIMIT,
    check_and_record_rate_limit,
    check_rate_limit,
    extract_email_address,
    get_schedule_lead_time_seconds,
    get_user_lock,
    init_db,
    list_users,
    mark_email_status,
    normalize_user_id,
    query_due_schedule_users,
    record_schedule_failure,
    reset_schedule_failure,
    use_user_context,
)
from market_agent.dispatcher.agent_factory import (
    _build_model_config,
    _expected_tool_names,
    build_agent,
)
from market_agent.dispatcher.commands import (
    _AUTO_REPLY_LOCAL_PARTS,
    _AUTO_REPLY_PRECEDENCE_VALUES,
    _BLOCKQUOTE_RE,
    _BLOCK_BREAK_RE,
    _DOCTYPE_RE,
    _HEADER_LINE_RE,
    _HTML_COMMENT_RE,
    _HTML_TAG_RE,
    _KNOWN_HTML_TAG_RE,
    _MOBILE_SIG_RE,
    _ON_START_RE,
    _ON_WROTE_RE,
    _ORIG_MSG_RE,
    _SIG_DELIM_RE,
    _SINGLE_CMD_RE,
    _STYLE_SCRIPT_RE,
    _WROTE_END_RE,
    _apply_pause_schedules,
    _apply_resume_schedules,
    _consume_inbound_llm_quota,
    _handle_quick_command,
    _is_auto_reply_message,
    _normalize_headers_map,
    _send_cooldown_reply_if_allowed,
    _send_zero_llm_onboarding_intro,
    _strip_html_if_present,
    extract_clean_reply_text,
    parse_quick_command,
)
from market_agent.dispatcher.config import (
    COOLDOWN_REPLY_RATE_BUCKET,
    DEFAULT_MAX_MODEL_CALLS,
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_SEND_EMAIL_ATTEMPTS,
    DEFAULT_MAX_SEND_EMAIL_SUCCESSES,
    DEFAULT_MAX_TOOL_CALLS,
    DEFAULT_MAX_WEB_SEARCH_CALLS,
    DEFAULT_MODEL,
    DEFAULT_THINKING_LEVEL,
    DEFAULT_TIER2_MAX_MODEL_CALLS,
    DEFAULT_TIER2_MAX_SEND_EMAIL_SUCCESSES,
    DEFAULT_TIER2_MAX_TOOL_CALLS,
    DEFAULT_TIER2_MAX_WEB_SEARCH_CALLS,
    INBOUND_LLM_RATE_BUCKET,
    PAUSE_COMMAND_TOKENS,
    QUICK_COMMAND_TOKENS,
    RESUME_COMMAND_TOKENS,
    UNIVERSAL_OPERATING_RULES,
    ExecutionBudgetHook,
    _AGENT_EXECUTION_ERRORS,
    build_active_tick_prompt,
    build_onboarding_prompt,
    resolve_dispatcher_attr,
    session_id_for_user,
)
from market_agent.dispatcher.pool import (
    MultiUserDispatcher,
    _callable_accepts_kwarg,
)
from market_agent.dispatcher.tick_research import (
    TIER_1_MAX_TURNS,
    TIER_1_TOTAL_TOKENS,
    TIER_2_MAX_TURNS,
    TIER_2_SYNTH_TOKENS_FLOOR,
    TIER_2_TOTAL_TOKENS_CAP,
    execute_routed_tick,
)
from market_agent.dispatcher.tick_runner import (
    TickContext,
    _wait_for_lead_time,
    run_user_tick,
)
from market_agent.dispatcher.tick_triage import aggregate_triage_meta
from market_agent.email_renderer import (
    render_command_reply,
    render_cooldown_email,
    render_onboarding_email,
)
from market_agent.jev_guard import evidence_scope
from market_agent.research import (
    build_model,
    compute_synth_token_budget,
    evaluate_alert_triggers,
    format_map_reduce_brief,
    prefetch_research_bundle,
    route_tick,
    run_map_reduce,
    step_down_selection,
)
from market_agent.scheduler import (
    compute_next_run_at,
    format_utc_iso,
    get_due_schedules,
    mark_schedules_run,
    parse_utc_iso,
)
from market_agent.tools import (
    ALL_AGENT_TOOLS,
    check_inbox,
    fetch_and_screen_inbox,
    is_untrusted_review,
    send_deterministic_email,
    send_email,
    use_dry_run,
    use_prefetched_inbox,
    use_scheduled_for,
    use_untrusted_review,
)

__all__ = [
    "ALL_AGENT_TOOLS",
    "COOLDOWN_REPLY_HOURLY_LIMIT",
    "COOLDOWN_REPLY_RATE_BUCKET",
    "DEFAULT_MAX_MODEL_CALLS",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "DEFAULT_MAX_SEND_EMAIL_ATTEMPTS",
    "DEFAULT_MAX_SEND_EMAIL_SUCCESSES",
    "DEFAULT_MAX_TOOL_CALLS",
    "DEFAULT_MAX_WEB_SEARCH_CALLS",
    "DEFAULT_MODEL",
    "DEFAULT_THINKING_LEVEL",
    "DEFAULT_TIER2_MAX_MODEL_CALLS",
    "DEFAULT_TIER2_MAX_SEND_EMAIL_SUCCESSES",
    "DEFAULT_TIER2_MAX_TOOL_CALLS",
    "DEFAULT_TIER2_MAX_WEB_SEARCH_CALLS",
    "DEFAULT_USER_ID",
    "ExecutionBudgetHook",
    "GeminiModel",
    "INBOUND_DAILY_LIMIT",
    "INBOUND_HOURLY_LIMIT",
    "INBOUND_LLM_RATE_BUCKET",
    "MultiUserDispatcher",
    "PAUSE_COMMAND_TOKENS",
    "QUICK_COMMAND_TOKENS",
    "RESUME_COMMAND_TOKENS",
    "TIER_1_MAX_TURNS",
    "TIER_1_TOTAL_TOKENS",
    "TIER_2_MAX_TURNS",
    "TIER_2_SYNTH_TOKENS_FLOOR",
    "TIER_2_TOTAL_TOKENS_CAP",
    "TickContext",
    "UNIVERSAL_OPERATING_RULES",
    "aggregate_triage_meta",
    "build_active_tick_prompt",
    "build_agent",
    "build_model",
    "build_onboarding_prompt",
    "compute_synth_token_budget",
    "create_harness",
    "evaluate_alert_triggers",
    "execute_routed_tick",
    "extract_clean_reply_text",
    "fetch_and_screen_inbox",
    "format_map_reduce_brief",
    "is_untrusted_review",
    "parse_quick_command",
    "prefetch_research_bundle",
    "resolve_dispatcher_attr",
    "route_tick",
    "run_map_reduce",
    "run_user_tick",
    "send_deterministic_email",
    "session_id_for_user",
    "step_down_selection",
    "use_dry_run",
    "use_prefetched_inbox",
    "use_scheduled_for",
    "use_untrusted_review",
]
