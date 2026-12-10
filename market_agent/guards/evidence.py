from __future__ import annotations

import contextlib
import contextvars
import threading
from typing import Any, Iterator

from market_agent.core import resolve_facade_attr
from market_agent.core.constants import SEARCH_CONTENT_MAX_CHARS
from market_agent.guards.scanners import _is_http_url

_URL_FIELD_KEYS = frozenset({"url", "link", "href", "canonical_url", "canonicalUrl"})

_EVIDENCE_BUFFER: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "market_agent_evidence_buffer",
    default=None,
)
_EVIDENCE_LOCK: contextvars.ContextVar[threading.Lock | None] = contextvars.ContextVar(
    "market_agent_evidence_lock",
    default=None,
)


def _buffer_var() -> contextvars.ContextVar[list[dict[str, Any]] | None]:
    return resolve_facade_attr("market_agent.jev_guard", "_EVIDENCE_BUFFER", _EVIDENCE_BUFFER)


def _lock_var() -> contextvars.ContextVar[threading.Lock | None]:
    return resolve_facade_attr("market_agent.jev_guard", "_EVIDENCE_LOCK", _EVIDENCE_LOCK)


@contextlib.contextmanager
def evidence_scope() -> Iterator[list[dict[str, Any]]]:
    buf_var = _buffer_var()
    lock_var = _lock_var()
    bucket: list[dict[str, Any]] = []
    buf_token = buf_var.set(bucket)
    lock_token = lock_var.set(threading.Lock())
    try:
        yield bucket
    finally:
        buf_var.reset(buf_token)
        lock_var.reset(lock_token)


def record_evidence(source: str, payload: dict[str, Any]) -> None:
    bucket = _buffer_var().get()
    if bucket is None:
        return
    entry = {"source": source, "data": payload}
    lock = _lock_var().get()
    if lock is None:
        bucket.append(entry)
        return
    with lock:
        bucket.append(entry)


def get_evidence() -> list[dict[str, Any]]:
    bucket = _buffer_var().get()
    if bucket is None:
        return []
    lock = _lock_var().get()
    if lock is None:
        return list(bucket)
    with lock:
        return list(bucket)


def _walk_dict_urls(obj: dict[Any, Any], urls: set[str], depth: int) -> None:
    for key, value in obj.items():
        if key in _URL_FIELD_KEYS and isinstance(value, str):
            cleaned = value.strip()
            if _is_http_url(cleaned):
                urls.add(cleaned)
        elif isinstance(value, (dict, list)):
            _walk_urls(value, urls, depth=depth + 1)


def _walk_urls(obj: Any, urls: set[str], *, depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, dict):
        _walk_dict_urls(obj, urls, depth)
        return
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _walk_urls(item, urls, depth=depth + 1)


def _add_dict_url_fields(item: Any, fields: tuple[str, ...], urls: set[str]) -> None:
    if not isinstance(item, dict):
        return
    for fld in fields:
        val = item.get(fld)
        if isinstance(val, str) and _is_http_url(val):
            urls.add(val.strip())


def _collect_item_urls(items: Any, fields: tuple[str, ...], urls: set[str]) -> None:
    if not isinstance(items, list):
        return
    for item in items:
        _add_dict_url_fields(item, fields, urls)


def _extract_data_urls(data: Any, urls: set[str]) -> None:
    if not isinstance(data, dict):
        return
    news_map = data.get("news")
    if isinstance(news_map, dict):
        for items in news_map.values():
            _collect_item_urls(items, ("link", "url"), urls)
    _collect_item_urls(data.get("stories"), ("link", "url"), urls)
    _collect_item_urls(data.get("results"), ("url", "link"), urls)


def extract_evidence_urls(evidence: list[dict[str, Any]] | None) -> set[str]:
    urls: set[str] = set()
    if not evidence:
        return urls
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        _extract_data_urls(entry.get("data"), urls)
        _walk_urls(entry, urls)
    return urls


def _format_quote_line(quote: dict[str, Any]) -> str:
    ticker = quote.get("ticker", "")
    label = quote.get("label") or ticker
    price = quote.get("price")
    c1d = quote.get("change_1d_pct")
    extras = [
        f"{k}={v}%"
        for k, v in quote.items()
        if k.startswith("change_") and k != "change_1d_pct" and k.endswith("_pct")
    ]
    as_of = quote.get("as_of", "")
    price_str = f"${price:.2f}" if isinstance(price, (int, float)) else str(price)
    parts = [f"{ticker} ({label}): price={price_str}"]
    if isinstance(c1d, (int, float)):
        parts.append(f"1D={c1d:+.2f}%")
    parts.extend(extras)
    if as_of:
        parts.append(f"as_of={as_of}")
    return ", ".join(parts)


def _format_coin_line(coin_id: str, info: dict[str, Any]) -> str:
    usd = info.get("usd")
    chg = info.get("usd_24h_change")
    mcap = info.get("usd_market_cap")
    vol = info.get("usd_24h_vol")
    price_str = f"${usd:,.2f}" if isinstance(usd, (int, float)) else str(usd)
    parts = [f"Crypto {coin_id}: price={price_str}"]
    if isinstance(chg, (int, float)):
        parts.append(f"24h={chg:+.2f}%")
    if isinstance(mcap, (int, float)):
        parts.append(f"mcap=${mcap:,.0f}")
    if isinstance(vol, (int, float)):
        parts.append(f"vol24h=${vol:,.0f}")
    return ", ".join(parts)


def _append_market_lines(data: dict[str, Any], lines: list[str]) -> None:
    for quote in data.get("quotes") or []:
        if isinstance(quote, dict):
            lines.append(_format_quote_line(quote))
    for sym, metal in (data.get("spot_metals") or {}).items():
        if isinstance(metal, dict) and isinstance(metal.get("price"), (int, float)):
            name = metal.get("name") or sym
            lines.append(f"Spot {sym} ({name}): price=${metal['price']:.2f}")


def _append_crypto_lines(data: dict[str, Any], lines: list[str]) -> None:
    for coin_id, info in (data.get("coins") or {}).items():
        if isinstance(info, dict):
            lines.append(_format_coin_line(coin_id, info))
    for trend in data.get("trending") or []:
        if isinstance(trend, dict):
            lines.append(
                f"Trending coin: {trend.get('name', '')} ({trend.get('symbol', '')}) "
                f"rank={trend.get('market_cap_rank')}"
            )


def _append_news_lines(data: dict[str, Any], lines: list[str]) -> None:
    for src_label, items in (data.get("news") or {}).items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                lines.append(
                    f"News [{src_label}]: {item.get('title', '')} | "
                    f"published={item.get('published', '')} | url={item.get('link', '')}"
                )


def _append_story_and_search_lines(data: dict[str, Any], lines: list[str]) -> None:
    ticker = data.get("ticker", "")
    for story in data.get("stories") or []:
        if isinstance(story, dict):
            lines.append(
                f"TickerNews [{ticker}]: {story.get('title', '')} "
                f"({story.get('source', '')}) | url={story.get('link', '')}"
            )
    sr_query = data.get("query", "")
    for sr in data.get("results") or []:
        if isinstance(sr, dict):
            content = str(sr.get("content") or "")[:SEARCH_CONTENT_MAX_CHARS]
            lines.append(f"WebSearch [{sr_query}]: {sr.get('title', '')} — {content} | url={sr.get('url', '')}")


def _format_evidence_lines(evidence: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        data = entry.get("data")
        if not isinstance(data, dict):
            continue
        _append_market_lines(data, lines)
        _append_crypto_lines(data, lines)
        _append_news_lines(data, lines)
        _append_story_and_search_lines(data, lines)
    return lines


__all__ = [
    "_EVIDENCE_BUFFER",
    "_EVIDENCE_LOCK",
    "_URL_FIELD_KEYS",
    "_format_evidence_lines",
    "_walk_urls",
    "evidence_scope",
    "extract_evidence_urls",
    "get_evidence",
    "record_evidence",
]
