from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

import feedparser
import httpx
import requests
import yfinance as yf
from pydantic import ValidationError
from strands import tool

from market_agent.config_store import load_profile
from market_agent.jev_guard import record_evidence, screen_external_items
from market_agent.net_safety import (
    ResponseTooLargeError,
    UnsafeURLError,
    safe_fetch_bytes,
    sanitize_result_url,
)
from market_agent.schemas import TickerNewsInput, TopicNewsInput
from market_agent.tools.context import (
    HTTP_HEADERS,
    _YFINANCE_LOCK,
    _format_validation_error,
    _sanitize_error,
    _utc_now_iso,
    resolve_tool_attr,
)


def _build_news_sources(
    selected_topics: list[str],
    custom_feeds: list[Any],
    window: str,
) -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    for topic in selected_topics:
        q = quote_plus(f"{topic} when:{window}")
        url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
        sources.append((f"topic:{topic}", url))
    for feed in custom_feeds:
        if isinstance(feed, dict) and feed.get("url"):
            name = feed.get("name") or feed["url"]
            sources.append((f"feed:{name}", str(feed["url"])))
        elif isinstance(feed, str) and feed.strip():
            sources.append((f"feed:{feed.strip()}", feed.strip()))
    return sources


def _parse_rss_entries(raw_bytes: bytes, max_per_source: int) -> list[dict[str, str]]:
    parsed = resolve_tool_attr("feedparser", feedparser).parse(raw_bytes)
    items: list[dict[str, str]] = []
    for entry in parsed.entries[:max_per_source]:
        summary = (entry.get("summary") or "").strip()
        if len(summary) > 240:
            summary = summary[:237] + "..."
        raw_link = entry.get("link")
        safe_link = sanitize_result_url(raw_link if isinstance(raw_link, str) else None) or ""
        items.append(
            {
                "title": (entry.get("title") or "").strip(),
                "published": (entry.get("published") or "").strip(),
                "link": safe_link,
                "summary": summary,
            }
        )
    return items


def _fetch_news_sources(
    sources: list[tuple[str, str]],
    max_per_source: int,
) -> tuple[dict[str, list[dict[str, str]]], list[str]]:
    fetch_fn = resolve_tool_attr("safe_fetch_bytes", safe_fetch_bytes)
    news_by_source: dict[str, list[dict[str, str]]] = {}
    errors: list[str] = []
    for label, url in sources:
        try:
            raw_bytes, _final_url = fetch_fn(
                url,
                headers=HTTP_HEADERS,
                timeout=10.0,
                allow_http=False,
            )
            news_by_source[label] = _parse_rss_entries(raw_bytes, max_per_source)
        except (UnsafeURLError, ResponseTooLargeError, httpx.HTTPError, ValueError, OSError) as exc:
            errors.append(_sanitize_error(f"{label}: {exc}"))
    return news_by_source, errors


def _screen_news_by_source(
    news_by_source: dict[str, list[dict[str, str]]],
) -> tuple[dict[str, list[dict[str, str]]], int, str | None]:
    flat_items = [
        {"_source": src_label, **entry}
        for src_label, src_items in news_by_source.items()
        for entry in src_items
    ]
    if not flat_items:
        return news_by_source, 0, None
    screen_fn = resolve_tool_attr("screen_external_items", screen_external_items)
    clean_flat, stripped, guard_err = screen_fn(
        "get_topic_news",
        flat_items,
        text_fields=("title", "summary"),
    )
    filtered_by_source: dict[str, list[dict[str, str]]] = {lbl: [] for lbl in news_by_source}
    for item in clean_flat:
        src_label = item["_source"]
        filtered_by_source[src_label].append({k: v for k, v in item.items() if k != "_source"})
    return filtered_by_source, len(stripped), guard_err


def _resolve_rss_sources(
    validated: TopicNewsInput,
    profile: dict[str, Any] | None,
    custom_feeds: list[Any] | None,
) -> list[tuple[str, str]]:
    active_profile = (
        profile if profile is not None else resolve_tool_attr("load_profile", load_profile)()
    )
    tracking = active_profile.get("tracking", {})
    selected_topics = (
        list(validated.topics) if validated.topics is not None else list(tracking.get("topics", []))
    )
    if custom_feeds is not None:
        feeds = list(custom_feeds)
    else:
        feeds = list(tracking.get("news_feeds", [])) if validated.include_profile_feeds else []
    return _build_news_sources(selected_topics, feeds, validated.window)


def fetch_rss_items(
    topics: list[str] | None = None,
    include_profile_feeds: bool = True,
    window: str = "24h",
    max_per_source: int = 5,
    *,
    profile: dict[str, Any] | None = None,
    custom_feeds: list[Any] | None = None,
    record: bool = True,
) -> dict[str, Any]:
    now_iso = _utc_now_iso()
    try:
        validated = TopicNewsInput.model_validate(
            {
                "topics": topics,
                "include_profile_feeds": include_profile_feeds,
                "window": window,
                "max_per_source": max_per_source,
            }
        )
    except ValidationError as exc:
        return {"fetched_at_utc": now_iso, "news": {}, "errors": [_format_validation_error(exc)]}
    sources = _resolve_rss_sources(validated, profile, custom_feeds)
    if not sources:
        return {
            "fetched_at_utc": now_iso,
            "news": {},
            "note": "No topics or RSS feeds provided or configured in profile.",
        }
    news_by_source, errors = _fetch_news_sources(sources, validated.max_per_source)
    news_by_source, stripped_count, guard_err = _screen_news_by_source(news_by_source)
    if guard_err:
        errors.append(_sanitize_error(guard_err))
    result: dict[str, Any] = {"fetched_at_utc": now_iso, "news": news_by_source}
    if stripped_count:
        result["stripped_unsafe_items"] = stripped_count
    if errors:
        result["errors"] = errors
    if record:
        resolve_tool_attr("record_evidence", record_evidence)("get_topic_news", result)
    return result


@tool
def get_topic_news(
    topics: list[str] | None = None,
    include_profile_feeds: bool = True,
    window: str = "24h",
    max_per_source: int = 5,
) -> dict[str, Any]:
    """Fetch live news headlines for any topics (via Google News RSS) plus any RSS feeds in the user's SQLite profile.

    Args:
        topics: Optional list of search topics (e.g. ["gold price", "Bitcoin", "Federal Reserve"]).
            If omitted, uses `tracking.topics` from the user's profile.
        include_profile_feeds: Whether to also fetch any custom RSS feeds listed in `tracking.news_feeds`.
        window: Recency filter for Google News queries (default "24h").
        max_per_source: Max headlines returned per topic/feed (default 5).
    """
    return fetch_rss_items(
        topics=topics,
        include_profile_feeds=include_profile_feeds,
        window=window,
        max_per_source=max_per_source,
    )


def _parse_single_ticker_story(item: Any) -> dict[str, str] | None:
    content = item.get("content") if isinstance(item, dict) else None
    if not isinstance(content, dict):
        return None
    title = (content.get("title") or "").strip()
    if not title:
        return None
    canonical = content.get("canonicalUrl")
    provider = content.get("provider")
    raw_url = canonical.get("url") if isinstance(canonical, dict) else None
    source_name = provider.get("displayName", "") if isinstance(provider, dict) else ""
    return {
        "title": title,
        "source": source_name,
        "published": content.get("pubDate", ""),
        "link": sanitize_result_url(raw_url if isinstance(raw_url, str) else None) or "",
        "summary": (content.get("summary") or "").strip()[:240],
    }


def _extract_ticker_stories(raw_items: list[Any], max_items: int) -> list[dict[str, str]]:
    stories: list[dict[str, str]] = []
    for item in raw_items:
        story = _parse_single_ticker_story(item)
        if story is None:
            continue
        stories.append(story)
        if len(stories) >= max_items:
            break
    return stories


def fetch_news_items(
    ticker: str,
    max_items: int = 5,
    *,
    record: bool = True,
) -> dict[str, Any]:
    try:
        validated = TickerNewsInput.model_validate({"ticker": ticker, "max_items": max_items})
    except ValidationError as exc:
        return {"ticker": str(ticker or ""), "stories": [], "error": _format_validation_error(exc)}
    yf_lock = resolve_tool_attr("_YFINANCE_LOCK", _YFINANCE_LOCK)
    yf_mod = resolve_tool_attr("yf", yf)
    screen_fn = resolve_tool_attr("screen_external_items", screen_external_items)
    try:
        with yf_lock:
            raw_items = yf_mod.Ticker(validated.ticker).news or []
        stories = _extract_ticker_stories(raw_items, validated.max_items)
        clean_stories, stripped, guard_err = screen_fn(
            f"get_ticker_news:{validated.ticker}",
            stories,
            text_fields=("title", "summary", "source"),
        )
        result: dict[str, Any] = {"ticker": validated.ticker, "stories": clean_stories}
        if stripped:
            result["stripped_unsafe_items"] = len(stripped)
        if guard_err:
            result["guard_error"] = _sanitize_error(guard_err)
        if record:
            resolve_tool_attr("record_evidence", record_evidence)("get_ticker_news", result)
        return result
    except (
        requests.RequestException,
        httpx.HTTPError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        RuntimeError,
        OSError,
    ) as exc:
        return {"ticker": validated.ticker, "stories": [], "error": _sanitize_error(exc)}


@tool
def get_ticker_news(ticker: str, max_items: int = 5) -> dict[str, Any]:
    """Fetch recent Yahoo Finance news stories for any specific ticker symbol.

    Args:
        ticker: Yahoo Finance symbol (e.g. "NVDA", "GC=F", "^GSPC", "BTC-USD").
        max_items: Maximum number of news items to return (default 5).
    """
    return fetch_news_items(ticker=ticker, max_items=max_items)
