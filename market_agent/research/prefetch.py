from __future__ import annotations

import contextvars
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

import httpx

import market_agent.jev_guard as jev_guard
from market_agent.schemas.research import PrefetchBundle
from market_agent.tools.market_data import fetch_crypto_data, fetch_quotes_data
from market_agent.tools.news import fetch_news_items, fetch_rss_items

_PREFETCH_ERRORS = (OSError, ValueError, RuntimeError, TimeoutError, KeyError, httpx.HTTPError, TypeError, AttributeError)
_DEFAULT_MAX_CHARS = 6000
_MAX_ITEMS_IN_TEXT = 15


def _submit_with_context(pool: ThreadPoolExecutor, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Future[Any]:
    return pool.submit(contextvars.copy_context().run, fn, *args, **kwargs)


def _list_field(data: dict[str, Any], key: str) -> list[Any]:
    val = data.get(key)
    return val if isinstance(val, list) else []


def _dict_field(data: dict[str, Any], key: str) -> dict[str, Any]:
    val = data.get(key)
    return val if isinstance(val, dict) else {}


def _merge_quotes_result(data: Any, prices: dict[str, dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(data, dict):
        return
    for quote in _list_field(data, "quotes"):
        if isinstance(quote, dict) and quote.get("ticker"):
            prices[str(quote["ticker"])] = quote
    for sym, metal in _dict_field(data, "spot_metals").items():
        if isinstance(metal, dict) and sym not in prices:
            prices[str(sym)] = metal
    errors.extend(f"quotes: {err}" for err in _list_field(data, "errors"))


def _merge_crypto_result(data: Any, crypto: dict[str, dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(data, dict):
        return
    for coin_id, info in _dict_field(data, "coins").items():
        if isinstance(info, dict):
            crypto[str(coin_id)] = info
    for key in ("error", "coins_error", "trending_error"):
        if data.get(key):
            errors.append(f"crypto: {data[key]}")


def _merge_ticker_news_result(ticker: str, data: Any, news_items: list[dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(data, dict):
        return
    for story in _list_field(data, "stories"):
        if isinstance(story, dict):
            news_items.append({"ticker": ticker, **story})
    for key in ("error", "guard_error"):
        if data.get(key):
            errors.append(f"news:{ticker}: {data[key]}")


def _merge_rss_result(data: Any, rss_items: list[dict[str, Any]], errors: list[str]) -> None:
    if not isinstance(data, dict):
        return
    for src_label, items in _dict_field(data, "news").items():
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                rss_items.append({"source": src_label, **item})
    errors.extend(f"rss: {err}" for err in _list_field(data, "errors"))


def _split_filtered_items(clean: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kept_news: list[dict[str, Any]] = []
    kept_rss: list[dict[str, Any]] = []
    for item in clean:
        stripped_item = {k: v for k, v in item.items() if k != "_kind"}
        (kept_news if item.get("_kind") == "news" else kept_rss).append(stripped_item)
    return kept_news, kept_rss


def _apply_relevance_filter(
    news_items: list[dict[str, Any]], rss_items: list[dict[str, Any]],
    relevance_context: str, min_relevance: float, errors: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ctx_text = str(relevance_context or "").strip()
    if not ctx_text or min_relevance <= 0.0 or (not news_items and not rss_items):
        return news_items, rss_items
    tagged = [{"_kind": "news", **item} for item in news_items]
    tagged.extend({"_kind": "rss", **item} for item in rss_items)
    clean, _stripped, guard_err = jev_guard.screen_external_items(
        "prefetch_relevance", tagged, text_fields=("title", "summary", "source"),
        relevance_context=ctx_text, min_relevance=min_relevance,
    )
    if guard_err:
        errors.append(f"relevance: {guard_err}")
        return news_items, rss_items
    return _split_filtered_items(clean)


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _format_price_lines(prices: dict[str, dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for sym, info in prices.items():
        price, pct = info.get("price"), info.get("change_1d_pct")
        p_str = f"${price:.2f}" if _is_num(price) else str(price)
        pct_str = f" ({pct:+.2f}% 1D)" if _is_num(pct) else ""
        lines.append(f"- {sym}: {p_str}{pct_str}")
    return lines


def _format_crypto_lines(crypto: dict[str, dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for coin_id, info in crypto.items():
        usd = info.get("usd", info.get("price"))
        chg = info.get("usd_24h_change", info.get("change_1d_pct"))
        p_str = f"${usd:,.2f}" if _is_num(usd) else str(usd)
        chg_str = f" ({chg:+.2f}% 24h)" if _is_num(chg) else ""
        lines.append(f"- {coin_id}: {p_str}{chg_str}")
    return lines


def _format_item_lines(items: list[dict[str, Any]], prefix_key: str) -> list[str]:
    lines: list[str] = []
    for item in items[:_MAX_ITEMS_IN_TEXT]:
        tag = item.get(prefix_key) or item.get("source") or ""
        title = str(item.get("title") or "").strip()
        link = str(item.get("link") or item.get("url") or "").strip()
        lines.append(f"- [{tag}] {title}" + (f" | {link}" if link else ""))
    return lines


def format_prefetch_bundle(bundle: PrefetchBundle, max_chars: int = _DEFAULT_MAX_CHARS) -> str:
    sections: list[str] = []
    if bundle.prices:
        sections.append("PRICES:\n" + "\n".join(_format_price_lines(bundle.prices)))
    if bundle.crypto:
        sections.append("CRYPTO:\n" + "\n".join(_format_crypto_lines(bundle.crypto)))
    if bundle.news_items:
        sections.append("TICKER NEWS:\n" + "\n".join(_format_item_lines(bundle.news_items, "ticker")))
    if bundle.rss_items:
        sections.append("TOPIC & RSS NEWS:\n" + "\n".join(_format_item_lines(bundle.rss_items, "source")))
    if bundle.errors:
        sections.append("FETCH NOTES:\n" + "\n".join(f"- {err}" for err in bundle.errors[:10]))
    text = "\n\n".join(sections)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars] if max_chars <= 3 else text[: max_chars - 3].rstrip() + "..."


def _submit_prefetch_tasks(pool: ThreadPoolExecutor, scope: dict[str, Any]) -> list[tuple[str, str, Future[Any]]]:
    tickers = list(_list_field(scope, "tickers"))
    spot_metals = list(_list_field(scope, "spot_metals"))
    coins = list(_list_field(scope, "crypto") or _list_field(scope, "crypto_ids"))
    topics = list(_list_field(scope, "topics"))
    feeds = list(_list_field(scope, "news_feeds"))
    tasks: list[tuple[str, str, Future[Any]]] = []
    if tickers or spot_metals:
        tasks.append(("quotes", "quotes", _submit_with_context(pool, fetch_quotes_data, tickers=tickers, spot_metals=spot_metals, record=True)))
    if coins:
        tasks.append(("crypto", "crypto", _submit_with_context(pool, fetch_crypto_data, coins=coins, include_trending=False, record=True)))
    for sym in tickers:
        tasks.append(("news", sym, _submit_with_context(pool, fetch_news_items, ticker=sym, max_items=3, record=True)))
    if topics or feeds:
        tasks.append(("rss", "rss", _submit_with_context(pool, fetch_rss_items, topics=topics, include_profile_feeds=bool(feeds), custom_feeds=feeds, record=True)))
    return tasks


def _collect_futures(
    tasks: list[tuple[str, str, Future[Any]]], prices: dict[str, dict[str, Any]],
    crypto: dict[str, dict[str, Any]], news_items: list[dict[str, Any]],
    rss_items: list[dict[str, Any]], errors: list[str],
) -> None:
    for kind, label, fut in tasks:
        try:
            data = fut.result()
        except _PREFETCH_ERRORS as exc:
            errors.append(f"{label}: {exc}")
            continue
        if kind == "quotes":
            _merge_quotes_result(data, prices, errors)
        elif kind == "crypto":
            _merge_crypto_result(data, crypto, errors)
        elif kind == "news":
            _merge_ticker_news_result(label, data, news_items, errors)
        elif kind == "rss":
            _merge_rss_result(data, rss_items, errors)


def prefetch_research_bundle(
    scope: dict[str, Any], max_workers: int = 4, relevance_context: str = "", min_relevance: float = 0.0,
) -> PrefetchBundle:
    prices: dict[str, dict[str, Any]] = {}
    crypto: dict[str, dict[str, Any]] = {}
    news_items: list[dict[str, Any]] = []
    rss_items: list[dict[str, Any]] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        tasks = _submit_prefetch_tasks(pool, scope)
        _collect_futures(tasks, prices, crypto, news_items, rss_items, errors)
    news_items, rss_items = _apply_relevance_filter(news_items, rss_items, relevance_context, min_relevance, errors)
    raw = PrefetchBundle(prices=prices, crypto=crypto, news_items=news_items, rss_items=rss_items, errors=errors)
    return PrefetchBundle(
        prices=prices, crypto=crypto, news_items=news_items, rss_items=rss_items,
        errors=errors, compact_text=format_prefetch_bundle(raw),
    )


__all__ = ["format_prefetch_bundle", "prefetch_research_bundle"]
