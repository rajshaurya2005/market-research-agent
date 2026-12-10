from __future__ import annotations

import contextlib
import contextvars
import copy
import datetime as dt
import os
import re
import sys
import threading
from typing import Any, Iterator

import resend
from pydantic import ValidationError

from market_agent.core import (
    HTTP_HEADERS,
    MAX_THREAD_REFERENCES,
    RATE_LIMIT_DAY_SECONDS,
    resolve_facade_attr,
)
from market_agent.jev_guard import scrub_sensitive_text

_DRY_RUN_CTX: contextvars.ContextVar[bool | None] = contextvars.ContextVar(
    "market_agent_dry_run",
    default=None,
)
_SCHEDULED_FOR_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "market_agent_scheduled_for",
    default=None,
)
_PREFETCHED_INBOX_CTX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "market_agent_prefetched_inbox",
    default=None,
)
_UNTRUSTED_REVIEW_CTX: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "market_agent_untrusted_review",
    default=False,
)

_RESEND_LOCK = threading.Lock()
_CONFIGURED_RESEND_KEY = ""
_YFINANCE_LOCK = threading.Lock()

_REPLY_PREFIX_RE = re.compile(r"^(?:\s*(?:re|fwd?)\s*:\s*)+", re.IGNORECASE)
_HEADER_CTRL_RE = re.compile(r"[\r\n\x00-\x1f\x7f]+")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_AUTH_RESULTS_FAIL_RE = re.compile(r"\b(?:spf|dkim|dmarc)\s*=\s*(?:fail|softfail)\b", re.IGNORECASE)
_RECEIVED_SPF_FAIL_RE = re.compile(r"^\s*(?:fail|softfail)\b", re.IGNORECASE)
_MAX_THREAD_REFERENCES = MAX_THREAD_REFERENCES
_RATE_LIMIT_DAY_SECONDS = RATE_LIMIT_DAY_SECONDS
_WEB_SEARCH_TIMEOUT_SECONDS = 12.0
_MAX_ERROR_CHARS = 400


def resolve_tool_attr(attr: str, default: Any) -> Any:
    return resolve_facade_attr("market_agent.tools", attr, default)


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


@contextlib.contextmanager
def use_dry_run(enabled: bool = True) -> Iterator[bool]:
    flag = bool(enabled)
    token = _DRY_RUN_CTX.set(flag)
    try:
        yield flag
    finally:
        _DRY_RUN_CTX.reset(token)


def is_dry_run() -> bool:
    ctx_val = _DRY_RUN_CTX.get()
    if ctx_val is not None:
        return bool(ctx_val)
    return os.getenv("MARKET_AGENT_DRY_RUN", "").strip().lower() in {"1", "true", "yes"}


@contextlib.contextmanager
def use_scheduled_for(slot: str | None) -> Iterator[str | None]:
    clean_slot = slot.strip() if isinstance(slot, str) and slot.strip() else None
    token = _SCHEDULED_FOR_CTX.set(clean_slot)
    try:
        yield clean_slot
    finally:
        _SCHEDULED_FOR_CTX.reset(token)


def get_scheduled_for() -> str | None:
    return _SCHEDULED_FOR_CTX.get()


@contextlib.contextmanager
def use_prefetched_inbox(payload: dict[str, Any] | None) -> Iterator[dict[str, Any] | None]:
    cached = copy.deepcopy(payload) if isinstance(payload, dict) else None
    token = _PREFETCHED_INBOX_CTX.set(cached)
    try:
        yield cached
    finally:
        _PREFETCHED_INBOX_CTX.reset(token)


@contextlib.contextmanager
def use_untrusted_review(active: bool = True) -> Iterator[bool]:
    flag = bool(active)
    token = _UNTRUSTED_REVIEW_CTX.set(flag)
    try:
        yield flag
    finally:
        _UNTRUSTED_REVIEW_CTX.reset(token)


def is_untrusted_review() -> bool:
    return bool(_UNTRUSTED_REVIEW_CTX.get())


def _is_server_mode() -> bool:
    return os.getenv("MARKET_AGENT_SERVER_MODE", "").strip().lower() in {"1", "true", "yes"}


def _ensure_resend_api_key(api_key: str) -> None:
    global _CONFIGURED_RESEND_KEY
    lock = resolve_tool_attr("_RESEND_LOCK", _RESEND_LOCK)
    resend_mod = resolve_tool_attr("resend", resend)
    with lock:
        if _CONFIGURED_RESEND_KEY != api_key or resend_mod.api_key != api_key:
            resend_mod.api_key = api_key
            _CONFIGURED_RESEND_KEY = api_key
            facade = sys.modules.get("market_agent.tools")
            if facade is not None:
                setattr(facade, "_CONFIGURED_RESEND_KEY", api_key)


def _sanitize_error(err: Any) -> str:
    raw = str(err or "").strip()
    if not raw:
        return "Unexpected error."
    scrub_fn = resolve_tool_attr("scrub_sensitive_text", scrub_sensitive_text)
    cleaned = _HEADER_CTRL_RE.sub(" ", scrub_fn(raw)).strip()
    if len(cleaned) > _MAX_ERROR_CHARS:
        cleaned = cleaned[: _MAX_ERROR_CHARS - 3].rstrip() + "..."
    return cleaned or "Unexpected error."


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False):
        loc = ".".join(str(x) for x in err.get("loc", ()))
        msg = str(err.get("msg") or "invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return _sanitize_error("; ".join(parts) or "Validation error.")


def _sanitize_profile_for_llm(profile: dict[str, Any]) -> dict[str, Any]:
    clean = copy.deepcopy(profile)
    inbox = clean.get("inbox")
    if isinstance(inbox, dict):
        inbox.pop("processed_email_ids", None)
    return clean
