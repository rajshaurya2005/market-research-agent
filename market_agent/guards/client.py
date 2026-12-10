from __future__ import annotations

import os
import threading
from dataclasses import dataclass, field
from typing import Any

import httpx
from dotenv import load_dotenv
from typesafe_sdk import TypeSafeClient, TypeSafeError

from market_agent.core import resolve_facade_attr
from market_agent.core.constants import (
    DEFAULT_JEV_MODEL,
    INBOUND_BODY_MAX_CHARS,
    INBOUND_FROM_MAX_CHARS,
    INBOUND_SUBJECT_MAX_CHARS,
    SEARCH_CONTENT_MAX_CHARS,
    SEARCH_QUERY_MAX_CHARS,
    SEARCH_TITLE_MAX_CHARS,
    SEARCH_URL_MAX_CHARS,
)

load_dotenv()

INBOUND_QUARANTINE_THRESHOLD = 0.7
INBOUND_REVIEW_THRESHOLD = 0.3
INBOUND_SEVERITY_QUARANTINE_LEVEL = 2.0
INDIRECT_INJECTION_THRESHOLD = 0.5
SEARCH_INJECTION_THRESHOLD = 0.5
SEARCH_RELEVANCE_MIN_THRESHOLD = 0.5
STATE_MUTATION_BLOCK_THRESHOLD = 0.5
OUTBOUND_SUPPORT_MIN_THRESHOLD = 0.7
OUTBOUND_HAZARD_BLOCK_THRESHOLD = 0.5
OUTBOUND_SEVERITY_BLOCK_LEVEL = 2.0
ALERT_CATALYST_THRESHOLD = 0.7
ALERT_CATALYST_MAX_ITEMS = 20
ALERT_PROFILE_MAX_CHARS = 1500
RELEVANCE_CONTEXT_MAX_CHARS = 1500

_CLIENT_INIT_ERRORS = (
    TypeSafeError,
    httpx.HTTPError,
    RuntimeError,
    ValueError,
    TypeError,
    OSError,
)
_GUARD_API_ERRORS = (
    TypeSafeError,
    httpx.HTTPError,
    KeyError,
    AttributeError,
    ValueError,
    TypeError,
    RuntimeError,
    OSError,
)

_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: TypeSafeClient | None = None
_SHARED_CLIENT_KEY: tuple[str, str] | None = None
_MISSING_KEY_WARNED = False


@dataclass(frozen=True)
class GuardDecision:
    action: str
    reason: str
    scores: dict[str, float] = field(default_factory=dict)
    violations: list[str] = field(default_factory=list)
    skipped: bool = False
    error: str | None = None
    transient: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


def guard_mode(server_mode: bool | None = None) -> str:
    raw = os.getenv("JEV_GUARD_MODE", "").strip().lower()
    if raw in {"auto", "required", "off"}:
        return raw
    if server_mode is not None:
        is_server = bool(server_mode)
    else:
        is_server = os.getenv("MARKET_AGENT_SERVER_MODE", "").strip().lower() in {"1", "true", "yes"}
    return "required" if is_server else "auto"


def get_jev_model() -> str:
    return os.getenv("TYPESAFE_MODEL", DEFAULT_JEV_MODEL).strip() or DEFAULT_JEV_MODEL


def is_jev_configured() -> bool:
    return bool(os.getenv("TYPESAFE_API_KEY", "").strip())


def _warn_missing_key() -> None:
    global _MISSING_KEY_WARNED
    if not _MISSING_KEY_WARNED:
        _MISSING_KEY_WARNED = True
        print("[jev_guard] TYPESAFE_API_KEY not set; Jev API screening inactive (deterministic gates active).")


def get_typesafe_client() -> TypeSafeClient | None:
    global _SHARED_CLIENT, _SHARED_CLIENT_KEY
    mode = resolve_facade_attr("market_agent.jev_guard", "guard_mode", guard_mode)()
    if mode == "off":
        return None
    api_key = os.getenv("TYPESAFE_API_KEY", "").strip()
    if not api_key:
        if mode == "required":
            raise RuntimeError("JEV_GUARD_MODE=required but TYPESAFE_API_KEY is not set.")
        _warn_missing_key()
        return None
    model = _resolve_jev_model()
    client_cls = resolve_facade_attr("market_agent.jev_guard", "TypeSafeClient", TypeSafeClient)
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is None or _SHARED_CLIENT_KEY != (api_key, model):
            _SHARED_CLIENT = client_cls(api_key=api_key, model=model)
            _SHARED_CLIENT_KEY = (api_key, model)
        return _SHARED_CLIENT


def _resolve_jev_model() -> str:
    model_fn = resolve_facade_attr("market_agent.jev_guard", "get_jev_model", get_jev_model)
    return model_fn()


def _resolve_client(client: TypeSafeClient | None) -> tuple[TypeSafeClient | None, str | None]:
    if client is not None:
        return client, None
    getter = resolve_facade_attr("market_agent.jev_guard", "get_typesafe_client", get_typesafe_client)
    try:
        return getter(), None
    except _CLIENT_INIT_ERRORS as exc:
        return None, str(exc)


def _extract_noul(response: Any, key: str) -> float:
    ans = response.answers[key]
    return float(ans.noul)


def _extract_noul_optional(response: Any, key: str, default: float) -> float:
    ans = response.answers.get(key)
    if ans is None:
        return default
    return float(ans.noul)


def _extract_score(response: Any, key: str) -> float:
    ans = response.answers[key]
    return float(ans.score)


__all__ = [
    "ALERT_CATALYST_MAX_ITEMS",
    "ALERT_CATALYST_THRESHOLD",
    "ALERT_PROFILE_MAX_CHARS",
    "DEFAULT_JEV_MODEL",
    "GuardDecision",
    "INBOUND_BODY_MAX_CHARS",
    "INBOUND_FROM_MAX_CHARS",
    "INBOUND_QUARANTINE_THRESHOLD",
    "INBOUND_REVIEW_THRESHOLD",
    "INBOUND_SEVERITY_QUARANTINE_LEVEL",
    "INBOUND_SUBJECT_MAX_CHARS",
    "INDIRECT_INJECTION_THRESHOLD",
    "OUTBOUND_HAZARD_BLOCK_THRESHOLD",
    "OUTBOUND_SEVERITY_BLOCK_LEVEL",
    "OUTBOUND_SUPPORT_MIN_THRESHOLD",
    "RELEVANCE_CONTEXT_MAX_CHARS",
    "SEARCH_CONTENT_MAX_CHARS",
    "SEARCH_INJECTION_THRESHOLD",
    "SEARCH_QUERY_MAX_CHARS",
    "SEARCH_RELEVANCE_MIN_THRESHOLD",
    "SEARCH_TITLE_MAX_CHARS",
    "SEARCH_URL_MAX_CHARS",
    "STATE_MUTATION_BLOCK_THRESHOLD",
    "TypeSafeClient",
    "TypeSafeError",
    "_CLIENT_INIT_ERRORS",
    "_CLIENT_LOCK",
    "_GUARD_API_ERRORS",
    "_MISSING_KEY_WARNED",
    "_SHARED_CLIENT",
    "_SHARED_CLIENT_KEY",
    "_extract_noul",
    "_extract_noul_optional",
    "_extract_score",
    "_resolve_client",
    "_resolve_jev_model",
    "get_jev_model",
    "get_typesafe_client",
    "guard_mode",
    "is_jev_configured",
]
