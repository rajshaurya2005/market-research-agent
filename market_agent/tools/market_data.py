from __future__ import annotations

import os
from typing import Any

import httpx
import requests
import yfinance as yf
from pydantic import ValidationError
from strands import tool

from market_agent.config_store import load_profile
from market_agent.jev_guard import record_evidence, screen_external_items
from market_agent.net_safety import validate_spot_metal_code
from market_agent.schemas import CryptoPulseInput, MarketSnapshotInput
from market_agent.tools.context import (
    HTTP_HEADERS,
    _YFINANCE_LOCK,
    _format_validation_error,
    _sanitize_error,
    _utc_now_iso,
    resolve_tool_attr,
)


def _fetch_spot_metal(symbol: str) -> dict[str, Any] | None:
    try:
        code = validate_spot_metal_code(symbol)
    except ValueError:
        return None
    httpx_mod = resolve_tool_attr("httpx", httpx)
    try:
        resp = httpx_mod.get(
            f"https://api.gold-api.com/price/{code}",
            headers=HTTP_HEADERS,
            timeout=10.0,
        )
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict) or "price" not in data:
            return None
        return {
            "symbol": code,
            "name": data.get("name", code),
            "price": round(float(data["price"]), 2),
            "updated_at": data.get("updatedAt"),
        }
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def _build_ticker_meta(tracking: dict[str, Any]) -> dict[str, dict[str, str]]:
    ticker_meta: dict[str, dict[str, str]] = {}
    for entry in tracking.get("tickers", []):
        if isinstance(entry, dict) and entry.get("symbol"):
            ticker_meta[entry["symbol"]] = entry
        elif isinstance(entry, str):
            ticker_meta[entry] = {"symbol": entry, "label": entry, "category": ""}
    return ticker_meta


def _extract_quote_row(
    df: Any,
    sym: str,
    period: str,
    meta: dict[str, str],
) -> tuple[dict[str, Any] | None, str | None]:
    try:
        sub = df[sym] if sym in df.columns else df
        close_obj = sub["Close"].dropna()
        close_series = close_obj.iloc[:, 0] if getattr(close_obj, "ndim", 1) > 1 else close_obj
        if close_series.empty:
            return None, f"{sym}: no recent price data"
        latest = float(close_series.iloc[-1])
        prev_1d = float(close_series.iloc[-2]) if len(close_series) >= 2 else latest
        prev_period = float(close_series.iloc[0])
        change_1d_pct = ((latest - prev_1d) / prev_1d * 100.0) if prev_1d else 0.0
        change_period_pct = ((latest - prev_period) / prev_period * 100.0) if prev_period else 0.0
        return (
            {
                "ticker": sym,
                "label": meta.get("label") or sym,
                "category": meta.get("category") or "",
                "price": round(latest, 2),
                "change_1d_pct": round(change_1d_pct, 2),
                f"change_{period}_pct": round(change_period_pct, 2),
                "as_of": str(close_series.index[-1].date()),
            },
            None,
        )
    except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
        return None, _sanitize_error(f"{sym}: {exc}")


def _fetch_yfinance_quotes(
    symbols: list[str],
    period: str,
    ticker_meta: dict[str, dict[str, str]],
) -> tuple[list[dict[str, Any]], list[str]]:
    yf_lock = resolve_tool_attr("_YFINANCE_LOCK", _YFINANCE_LOCK)
    yf_mod = resolve_tool_attr("yf", yf)
    quotes: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        with yf_lock:
            df = yf_mod.download(
                tickers=symbols,
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=False,
            )
    except (
        requests.RequestException,
        httpx.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        OSError,
    ) as exc:
        return [], [_sanitize_error(f"yfinance download failed: {exc}")]
    if df is None:
        return quotes, errors
    for sym in symbols:
        row, err = _extract_quote_row(df, sym, period, ticker_meta.get(sym, {}))
        if row is not None:
            quotes.append(row)
        elif err:
            errors.append(err)
    return quotes, errors


def _fetch_spot_metals_map(raw_metals: list[str]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    fetch_metal_fn = resolve_tool_attr("_fetch_spot_metal", _fetch_spot_metal)
    spot_data: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for metal in raw_metals:
        try:
            code = validate_spot_metal_code(metal)
        except ValueError as exc:
            errors.append(_sanitize_error(exc))
            continue
        data = fetch_metal_fn(code)
        if data:
            spot_data[code] = data
        else:
            errors.append(f"spot metal {code}: failed to fetch")
    return spot_data, errors


def _resolve_snapshot_targets(
    validated: MarketSnapshotInput,
    profile: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, str]], list[str], list[str]]:
    active_profile = (
        profile if profile is not None else resolve_tool_attr("load_profile", load_profile)()
    )
    tracking = active_profile.get("tracking", {})
    ticker_meta = _build_ticker_meta(tracking)
    symbols = list(validated.tickers) if validated.tickers is not None else list(ticker_meta.keys())
    raw_metals = (
        list(validated.spot_metals)
        if validated.spot_metals is not None
        else list(tracking.get("spot_metals", []))
    )
    return ticker_meta, symbols, raw_metals


def fetch_quotes_data(
    tickers: list[str] | None = None,
    spot_metals: list[str] | None = None,
    period: str = "5d",
    *,
    profile: dict[str, Any] | None = None,
    record: bool = True,
) -> dict[str, Any]:
    now_iso = _utc_now_iso()
    try:
        validated = MarketSnapshotInput.model_validate(
            {"tickers": tickers, "spot_metals": spot_metals, "period": period}
        )
    except ValidationError as exc:
        return {"fetched_at_utc": now_iso, "quotes": [], "errors": [_format_validation_error(exc)]}
    ticker_meta, symbols, raw_metals = _resolve_snapshot_targets(validated, profile)
    result: dict[str, Any] = {"fetched_at_utc": now_iso, "quotes": []}
    errors: list[str] = []
    if symbols:
        quotes, quote_errors = _fetch_yfinance_quotes(symbols, validated.period, ticker_meta)
        result["quotes"] = quotes
        errors.extend(quote_errors)
    if raw_metals:
        spot_data, metal_errors = _fetch_spot_metals_map(raw_metals)
        if spot_data:
            result["spot_metals"] = spot_data
        errors.extend(metal_errors)
    if not symbols and not raw_metals:
        result["note"] = "No tickers or spot metals provided or configured in profile."
    if errors:
        result["errors"] = errors
    if record:
        resolve_tool_attr("record_evidence", record_evidence)("get_market_snapshot", result)
    return result


@tool
def get_market_snapshot(
    tickers: list[str] | None = None,
    spot_metals: list[str] | None = None,
    period: str = "5d",
) -> dict[str, Any]:
    """Fetch live prices and percentage changes for any Yahoo Finance tickers and/or spot metals.

    If `tickers` or `spot_metals` are omitted, loads them dynamically from the user's SQLite profile.

    Args:
        tickers: Optional list of Yahoo Finance symbols (e.g. ["AAPL", "^GSPC", "GC=F", "BTC-USD"]).
        spot_metals: Optional list of spot metal codes (e.g. ["XAU", "XAG"]).
        period: Yahoo Finance lookback window for computing multi-day % change (default "5d").
    """
    return fetch_quotes_data(tickers=tickers, spot_metals=spot_metals, period=period)


def _fetch_crypto_prices(client: Any, coin_ids: list[str], result: dict[str, Any]) -> None:
    try:
        price_resp = client.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={
                "ids": ",".join(coin_ids),
                "vs_currencies": "usd",
                "include_market_cap": "true",
                "include_24hr_vol": "true",
                "include_24hr_change": "true",
            },
        )
        price_resp.raise_for_status()
        result["coins"] = price_resp.json()
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        result["coins_error"] = _sanitize_error(exc)


def _fetch_crypto_trending(client: Any, result: dict[str, Any]) -> None:
    screen_fn = resolve_tool_attr("screen_external_items", screen_external_items)
    try:
        trend_resp = client.get("https://api.coingecko.com/api/v3/search/trending")
        trend_resp.raise_for_status()
        trending_raw = trend_resp.json().get("coins", [])[:5]
        raw_trending = [
            {
                "name": c["item"].get("name"),
                "symbol": c["item"].get("symbol"),
                "market_cap_rank": c["item"].get("market_cap_rank"),
            }
            for c in trending_raw
            if isinstance(c, dict) and isinstance(c.get("item"), dict)
        ]
        clean_trending, stripped, guard_err = screen_fn(
            "get_crypto_pulse:trending",
            raw_trending,
            text_fields=("name", "symbol"),
        )
        result["trending"] = clean_trending
        if stripped:
            result["stripped_unsafe_trending"] = len(stripped)
        if guard_err:
            result["trending_guard_error"] = _sanitize_error(guard_err)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        result["trending_error"] = _sanitize_error(exc)


def fetch_crypto_data(
    coins: list[str] | None = None,
    include_trending: bool = True,
    *,
    profile: dict[str, Any] | None = None,
    record: bool = True,
) -> dict[str, Any]:
    now_iso = _utc_now_iso()
    try:
        validated = CryptoPulseInput.model_validate(
            {"coins": coins, "include_trending": include_trending}
        )
    except ValidationError as exc:
        return {"fetched_at_utc": now_iso, "error": _format_validation_error(exc)}
    active_profile = (
        profile if profile is not None else resolve_tool_attr("load_profile", load_profile)()
    )
    coin_ids = (
        list(validated.coins)
        if validated.coins is not None
        else list(active_profile.get("tracking", {}).get("crypto_ids", []))
    )
    headers = dict(HTTP_HEADERS)
    if api_key := os.getenv("COINGECKO_API_KEY"):
        headers["x-cg-demo-api-key"] = api_key
    result: dict[str, Any] = {"fetched_at_utc": now_iso}
    httpx_mod = resolve_tool_attr("httpx", httpx)
    with httpx_mod.Client(headers=headers, timeout=10.0) as client:
        if coin_ids:
            _fetch_crypto_prices(client, coin_ids, result)
        if validated.include_trending:
            _fetch_crypto_trending(client, result)
    if record:
        resolve_tool_attr("record_evidence", record_evidence)("get_crypto_pulse", result)
    return result


@tool
def get_crypto_pulse(
    coins: list[str] | None = None,
    include_trending: bool = True,
) -> dict[str, Any]:
    """Fetch crypto prices, 24h % change, market cap, 24h volume, and trending coins from CoinGecko.

    If `coins` is omitted, loads `tracking.crypto_ids` from the user's SQLite profile.

    Args:
        coins: Optional list of CoinGecko coin IDs (e.g. ["bitcoin", "ethereum"]).
        include_trending: Whether to include CoinGecko's top 5 trending coins.
    """
    return fetch_crypto_data(coins=coins, include_trending=include_trending)
