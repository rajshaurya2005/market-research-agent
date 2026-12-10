from __future__ import annotations

import math
from typing import Any, Callable

import market_agent.jev_guard as jev_guard
from market_agent.schemas.research import AlertCheckResult, AlertThresholds, PrefetchBundle

_DEFAULT_CATALYST_THRESHOLD = 0.7


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    num = float(value)
    return num if math.isfinite(num) else None


def _coerce_thresholds(raw: Any) -> AlertThresholds | None:
    if isinstance(raw, AlertThresholds):
        return raw
    if isinstance(raw, dict):
        return AlertThresholds.model_validate(raw)
    return None


def _merge_price_map(target: dict[str, float], incoming: dict[str, float], pick: Callable[[float, float], float]) -> None:
    for sym, price in incoming.items():
        key = sym.upper()
        target[key] = price if key not in target else pick(target[key], price)


def _merge_alert_thresholds(
    due_schedules: list[dict[str, Any]],
) -> tuple[float | None, dict[str, float], dict[str, float], float]:
    pct_thresh: float | None = None
    price_above: dict[str, float] = {}
    price_below: dict[str, float] = {}
    catalyst_vals: list[float] = []
    for sched in due_schedules:
        if not isinstance(sched, dict) or not sched.get("alert_only"):
            continue
        parsed = _coerce_thresholds(sched.get("alert_thresholds"))
        if parsed is None:
            continue
        if parsed.pct_change_1d is not None:
            pct_thresh = parsed.pct_change_1d if pct_thresh is None else min(pct_thresh, parsed.pct_change_1d)
        _merge_price_map(price_above, parsed.price_above, min)
        _merge_price_map(price_below, parsed.price_below, max)
        catalyst_vals.append(float(parsed.catalyst_threshold))
    catalyst_threshold = min(catalyst_vals) if catalyst_vals else _DEFAULT_CATALYST_THRESHOLD
    return pct_thresh, price_above, price_below, catalyst_threshold


def _check_asset_triggers(
    symbol: str,
    price: float | None,
    pct_change: float | None,
    pct_thresh: float | None,
    price_above: dict[str, float],
    price_below: dict[str, float],
    triggers: list[str],
) -> None:
    sym_key = symbol.upper()
    if pct_thresh is not None and pct_change is not None and abs(pct_change) >= pct_thresh:
        triggers.append(f"{symbol}: 1D move {pct_change:+.2f}% >= {pct_thresh:.2f}%")
    if price is not None and sym_key in price_above and price >= price_above[sym_key]:
        triggers.append(f"{symbol}: price ${price:.2f} >= above ${price_above[sym_key]:.2f}")
    if price is not None and sym_key in price_below and price <= price_below[sym_key]:
        triggers.append(f"{symbol}: price ${price:.2f} <= below ${price_below[sym_key]:.2f}")


def _evaluate_numeric_triggers(
    bundle: PrefetchBundle,
    pct_thresh: float | None,
    price_above: dict[str, float],
    price_below: dict[str, float],
) -> list[str]:
    triggers: list[str] = []
    for sym, info in bundle.prices.items():
        if not isinstance(info, dict):
            continue
        price = _as_finite_float(info.get("price"))
        pct = _as_finite_float(info.get("change_1d_pct", info.get("pct_change_1d")))
        _check_asset_triggers(sym, price, pct, pct_thresh, price_above, price_below, triggers)
    for coin_id, info in bundle.crypto.items():
        if not isinstance(info, dict):
            continue
        price = _as_finite_float(info.get("usd", info.get("price")))
        pct = _as_finite_float(info.get("usd_24h_change", info.get("change_1d_pct")))
        _check_asset_triggers(coin_id, price, pct, pct_thresh, price_above, price_below, triggers)
    return triggers


def _format_catalyst_trigger(raw_idx: Any, combined_items: list[dict[str, Any]], scores: Any) -> str | None:
    if isinstance(raw_idx, bool) or not isinstance(raw_idx, int):
        return None
    if raw_idx < 0 or raw_idx >= len(combined_items):
        return None
    title = str(combined_items[raw_idx].get("title") or "").strip() or f"item_{raw_idx}"
    score = scores.get(f"catalyst_{raw_idx}") if isinstance(scores, dict) else None
    suffix = f" (score={score:.2f})" if _as_finite_float(score) is not None else ""
    return f"{title}{suffix}"


def _evaluate_catalyst_triggers(
    combined_items: list[dict[str, Any]],
    profile_summary: str,
    threshold: float,
    client: Any,
) -> tuple[list[str], bool]:
    if not combined_items:
        return [], False
    decision = jev_guard.screen_alert_catalysts(
        combined_items, profile_summary, threshold=threshold, client=client
    )
    meta = decision.metadata if isinstance(decision.metadata, dict) else {}
    jev_outage = bool(meta.get("jev_outage")) or decision.action == "defer" or bool(decision.transient)
    if jev_outage:
        return [], True
    scores = meta.get("scores") if isinstance(meta.get("scores"), dict) else decision.scores
    triggers: list[str] = []
    for raw_idx in meta.get("triggered_indices") or []:
        formatted = _format_catalyst_trigger(raw_idx, combined_items, scores)
        if formatted is not None:
            triggers.append(formatted)
    return triggers, False


def _build_reason(numeric: list[str], catalysts: list[str], jev_outage: bool) -> str:
    if numeric and catalysts:
        return "Triggered by numeric thresholds and news catalysts."
    if numeric:
        return "Triggered by numeric thresholds (Jev outage ignored)." if jev_outage else "Triggered by numeric thresholds."
    if catalysts:
        return "Triggered by Jev alert catalysts."
    if jev_outage:
        return "No numeric triggers; catalyst screening deferred due to Jev outage."
    return "No numeric or catalyst alert thresholds triggered."


def evaluate_alert_triggers(
    bundle: PrefetchBundle,
    due_schedules: list[dict[str, Any]],
    profile_summary: str,
    client: Any = None,
) -> AlertCheckResult:
    pct_thresh, price_above, price_below, catalyst_threshold = _merge_alert_thresholds(due_schedules)
    numeric_triggers = _evaluate_numeric_triggers(bundle, pct_thresh, price_above, price_below)
    combined_items = list(bundle.news_items) + list(bundle.rss_items)
    catalyst_triggers, jev_outage = _evaluate_catalyst_triggers(
        combined_items, profile_summary, catalyst_threshold, client
    )
    triggered = bool(numeric_triggers) or bool(catalyst_triggers)
    reason = _build_reason(numeric_triggers, catalyst_triggers, jev_outage)
    return AlertCheckResult(
        triggered=triggered,
        numeric_triggers=numeric_triggers,
        catalyst_triggers=catalyst_triggers,
        jev_outage=jev_outage,
        reason=reason,
    )


__all__ = ["evaluate_alert_triggers"]
