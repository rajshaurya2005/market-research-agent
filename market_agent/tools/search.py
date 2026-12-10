from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests
from pydantic import ValidationError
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

from market_agent.db import (
    WEB_SEARCH_DAILY_LIMIT,
    check_and_record_rate_limit,
    get_current_user_id,
)
from market_agent.jev_guard import (
    SEARCH_CONTENT_MAX_CHARS,
    SEARCH_TITLE_MAX_CHARS,
    guard_mode,
    record_evidence,
    sanitize_search_query,
    screen_search_results,
)
from market_agent.net_safety import sanitize_result_url
from market_agent.schemas import WebSearchInput
from market_agent.tools.context import (
    _RATE_LIMIT_DAY_SECONDS,
    _WEB_SEARCH_TIMEOUT_SECONDS,
    _format_validation_error,
    _is_server_mode,
    _sanitize_error,
    _utc_now_iso,
    is_untrusted_review,
    resolve_tool_attr,
)

_TAVILY_ERRORS = (
    BadRequestError,
    ForbiddenError,
    InvalidAPIKeyError,
    MissingAPIKeyError,
    TavilyTimeoutError,
    UsageLimitExceededError,
    KeylessUnsupportedEndpointError,
    requests.RequestException,
    ValueError,
)


def _load_tavily_api_key() -> str:
    env_key = os.getenv("TAVILY_API_KEY", "").strip()
    if env_key:
        return env_key
    if _is_server_mode():
        return ""
    path_cls = resolve_tool_attr("Path", Path)
    config_path = path_cls.home() / ".tavily" / "config.json"
    if not config_path.is_file():
        return ""
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(cfg, dict):
        return ""
    cfg_key = cfg.get("apiKey") or cfg.get("api_key") or ""
    return cfg_key.strip() if isinstance(cfg_key, str) and cfg_key.strip() else ""


def _search_error_response(
    query: str,
    topic: str,
    time_range: str | None,
    error: str,
) -> dict[str, Any]:
    return {
        "query": query,
        "topic": topic,
        "time_range": time_range,
        "results": [],
        "stripped_unsafe_count": 0,
        "dropped_irrelevant_count": 0,
        "error": _sanitize_error(error),
    }


def _check_search_gates(scrubbed_query: str, raw_topic: Any) -> dict[str, Any] | None:
    topic_label = raw_topic if isinstance(raw_topic, str) else "finance"
    if is_untrusted_review():
        return _search_error_response(
            scrubbed_query[:400],
            topic_label,
            None,
            "web_search is blocked while processing an untrusted review email.",
        )
    mode_fn = resolve_tool_attr("guard_mode", guard_mode)
    if _is_server_mode() and mode_fn() == "off":
        return _search_error_response(
            scrubbed_query[:400],
            topic_label,
            None,
            "web_search is blocked in server mode when Jev guard is disabled.",
        )
    return None


def _execute_tavily_search(
    api_key: str,
    validated: WebSearchInput,
    effective_max_results: int,
) -> tuple[Any, str | None]:
    requests_mod = resolve_tool_attr("requests", requests)
    tavily_cls = resolve_tool_attr("TavilyClient", TavilyClient)
    try:
        with requests_mod.Session() as session:
            tavily_client = tavily_cls(api_key=api_key, session=session)
            raw_response = tavily_client.search(
                query=validated.query,
                topic=validated.topic,
                time_range=validated.time_range,
                max_results=effective_max_results,
                search_depth="basic",
                include_raw_content=False,
                timeout=_WEB_SEARCH_TIMEOUT_SECONDS,
            )
            return raw_response, None
    except _TAVILY_ERRORS as exc:
        return None, str(exc)


def _normalize_search_item(item: dict[str, Any]) -> dict[str, Any]:
    raw_score = item.get("score")
    try:
        score_val = round(float(raw_score), 4) if raw_score is not None else None
    except (TypeError, ValueError):
        score_val = None
    raw_url = item.get("url")
    safe_url = sanitize_result_url(raw_url if isinstance(raw_url, str) else None) or ""
    return {
        "title": str(item.get("title") or "")[:SEARCH_TITLE_MAX_CHARS],
        "url": safe_url,
        "content": str(item.get("content") or "")[:SEARCH_CONTENT_MAX_CHARS],
        "score": score_val,
    }


def _normalize_search_results(raw_response: Any, max_results: int) -> list[dict[str, Any]]:
    raw_results = raw_response.get("results") if isinstance(raw_response, dict) else []
    if not isinstance(raw_results, list):
        return []
    return [
        _normalize_search_item(item)
        for item in raw_results[:max_results]
        if isinstance(item, dict)
    ]


def _prepare_web_search(
    query: str,
    topic: str,
    time_range: str | None,
    max_results: int,
) -> tuple[WebSearchInput | None, str, dict[str, Any] | None]:
    raw_topic = topic.strip().lower() if isinstance(topic, str) else topic
    scrub_fn = resolve_tool_attr("sanitize_search_query", sanitize_search_query)
    scrubbed_query = scrub_fn(query) if isinstance(query, str) else ""
    gate_err = _check_search_gates(scrubbed_query, raw_topic)
    if gate_err is not None:
        return None, "", gate_err
    try:
        validated = WebSearchInput.model_validate(
            {
                "query": scrubbed_query,
                "topic": raw_topic,
                "time_range": time_range,
                "max_results": max_results,
            }
        )
    except ValidationError as exc:
        topic_label = raw_topic if isinstance(raw_topic, str) else "finance"
        return None, "", _search_error_response(
            scrubbed_query[:400], topic_label, None, _format_validation_error(exc)
        )
    api_key = resolve_tool_attr("_load_tavily_api_key", _load_tavily_api_key)()
    if not api_key:
        return None, "", _search_error_response(
            validated.query, validated.topic, validated.time_range, "TAVILY_API_KEY is not set."
        )
    uid = resolve_tool_attr("get_current_user_id", get_current_user_id)()
    rate_fn = resolve_tool_attr("check_and_record_rate_limit", check_and_record_rate_limit)
    if not rate_fn(uid, "web_search", WEB_SEARCH_DAILY_LIMIT, _RATE_LIMIT_DAY_SECONDS):
        return None, "", _search_error_response(
            validated.query,
            validated.topic,
            validated.time_range,
            f"Daily web_search rate limit ({WEB_SEARCH_DAILY_LIMIT}/day) exceeded.",
        )
    return validated, api_key, None


def _run_web_search(
    query: str,
    topic: str,
    time_range: str | None,
    max_results: int,
) -> dict[str, Any]:
    validated, api_key, prep_err = _prepare_web_search(query, topic, time_range, max_results)
    if prep_err is not None or validated is None:
        return prep_err or _search_error_response("", "finance", None, "Invalid search request.")
    effective_max_results = min(validated.max_results, 5)
    raw_response, search_err = _execute_tavily_search(api_key, validated, effective_max_results)
    if search_err is not None:
        return _search_error_response(validated.query, validated.topic, validated.time_range, search_err)
    normalized = _normalize_search_results(raw_response, effective_max_results)
    screen_fn = resolve_tool_attr("screen_search_results", screen_search_results)
    clean, stripped_unsafe, dropped_irrelevant, guard_err = screen_fn(validated.query, normalized)
    result: dict[str, Any] = {
        "fetched_at_utc": _utc_now_iso(),
        "query": validated.query,
        "topic": validated.topic,
        "time_range": validated.time_range,
        "results": clean,
        "stripped_unsafe_count": len(stripped_unsafe),
        "dropped_irrelevant_count": len(dropped_irrelevant),
    }
    if guard_err:
        result["guard_error"] = _sanitize_error(guard_err)
    resolve_tool_attr("record_evidence", record_evidence)("web_search", result)
    return result


@tool
def web_search(
    query: str,
    topic: str = "finance",
    time_range: str | None = "week",
    max_results: int = 5,
) -> dict[str, Any]:
    """Search the web via Tavily for live financial, company, macro, or news research.

    Results are screened by Jev for prompt injections and relevance before returning.

    Args:
        query: Search query string (non-empty, max 400 characters).
        topic: Search category: "finance" (default), "news", or "general".
        time_range: Optional recency filter: "day", "week" (default), "month", "year", or None.
        max_results: Maximum number of results to fetch, 1..5 (default 5).
    """
    return _run_web_search(query, topic, time_range, max_results)
