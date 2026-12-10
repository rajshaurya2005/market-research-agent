from __future__ import annotations

from typing import Any, Callable

from market_agent.rendering.styles import _truncate
from market_agent.schemas import OutboundSection


def _str_field(mapping: dict[str, Any], key: str, max_len: int) -> str:
    val = mapping.get(key)
    return _truncate(str(val), max_len) if val else ""


def _format_interval_cadence(schedule: dict[str, Any]) -> str:
    raw_mins = schedule.get("every_minutes")
    if raw_mins is None or isinstance(raw_mins, bool):
        return "interval"
    try:
        mins = int(raw_mins)
    except (TypeError, ValueError):
        return "interval"
    if mins <= 0:
        return "interval"
    return f"every {mins // 60}h" if mins % 60 == 0 else f"every {mins}m"


def _format_daily_cadence(schedule: dict[str, Any]) -> str:
    times_raw = schedule.get("times")
    if not isinstance(times_raw, list) or not times_raw:
        return "daily"
    clean_times = [t for x in times_raw[:6] if (t := _truncate(str(x), 16))]
    return f"daily at {', '.join(clean_times)}" if clean_times else "daily"


def _format_once_cadence(schedule: dict[str, Any]) -> str:
    run_at = _str_field(schedule, "run_at", 40)
    return f"once at {run_at}" if run_at else "one-shot"


_CADENCE_FORMATTERS: dict[str, Callable[[dict[str, Any]], str]] = {
    "interval": _format_interval_cadence,
    "daily": _format_daily_cadence,
    "once": _format_once_cadence,
}


def _format_schedule_label(schedule: dict[str, Any]) -> str:
    label = _str_field(schedule, "label", 100)
    if label:
        return label
    sched_id = _str_field(schedule, "id", 100)
    return sched_id if sched_id else "Unnamed schedule"


def _format_schedule_cadence(schedule: dict[str, Any]) -> str:
    raw_kind = schedule.get("kind")
    kind = str(raw_kind).strip().lower() if raw_kind else ""
    formatter = _CADENCE_FORMATTERS.get(kind)
    if formatter is not None:
        return formatter(schedule)
    cleaned_kind = _truncate(kind, 30)
    return cleaned_kind if cleaned_kind else "scheduled"


def _format_schedule_bullet(schedule: dict[str, Any]) -> str:
    label = _format_schedule_label(schedule)
    state = "Active" if schedule.get("enabled", True) else "Paused"
    cadence = _format_schedule_cadence(schedule)
    tz = _str_field(schedule, "timezone", 50) or "UTC"
    next_run = _str_field(schedule, "next_run_at", 40)
    parts = [f"{label} [{state}]", cadence, f"tz: {tz}"]
    if next_run:
        parts.append(f"next: {next_run}")
    return _truncate(" | ".join(parts), 580)


def _extract_ticker_symbol(entry: Any) -> str:
    if isinstance(entry, dict) and entry.get("symbol") is not None:
        return _truncate(str(entry["symbol"]), 30)
    if isinstance(entry, str):
        return _truncate(entry, 30)
    return ""


def _extract_ticker_bullet(tickers_raw: Any) -> str | None:
    if not isinstance(tickers_raw, list) or not tickers_raw:
        return None
    symbols = [sym for entry in tickers_raw[:20] if (sym := _extract_ticker_symbol(entry))]
    if not symbols:
        return None
    suffix = f" (+{len(tickers_raw) - 20} more)" if len(tickers_raw) > 20 else ""
    return _truncate("Tickers: " + ", ".join(symbols) + suffix, 580)


def _summarize_list_bullet(
    items_raw: Any,
    prefix: str,
    limit: int,
    item_max: int,
) -> str | None:
    if not isinstance(items_raw, list) or not items_raw:
        return None
    values = [v for item in items_raw[:limit] if (v := _truncate(str(item), item_max))]
    if not values:
        return None
    return _truncate(prefix + ", ".join(values), 580)


def _summarize_watchlist(profile: dict[str, Any]) -> list[str]:
    tracking = profile.get("tracking")
    if not isinstance(tracking, dict):
        return []
    candidates = [
        _extract_ticker_bullet(tracking.get("tickers")),
        _summarize_list_bullet(tracking.get("crypto_ids"), "Crypto: ", 20, 30),
        _summarize_list_bullet(tracking.get("spot_metals"), "Spot metals: ", 15, 20),
        _summarize_list_bullet(tracking.get("topics"), "Topics: ", 15, 60),
    ]
    return [bullet for bullet in candidates if bullet]


def _build_strategy_section(profile: dict[str, Any]) -> OutboundSection | None:
    strategy_block = profile.get("strategy")
    if not isinstance(strategy_block, dict):
        return None
    strat_bullets: list[str] = []
    styles_bullet = _summarize_list_bullet(strategy_block.get("styles"), "Styles: ", 10, 40)
    if styles_bullet:
        strat_bullets.append(styles_bullet)
    risk = _str_field(strategy_block, "risk_tolerance", 500)
    if risk:
        strat_bullets.append(_truncate(f"Risk tolerance: {risk}", 580))
    horizon = _str_field(strategy_block, "time_horizon", 500)
    if horizon:
        strat_bullets.append(_truncate(f"Time horizon: {horizon}", 580))
    if not strat_bullets:
        return None
    return OutboundSection(heading="Strategy Profile", bullets=strat_bullets)


def _schedule_overflow_note(
    total: int,
    *,
    overflow_label: str,
    empty_message: str,
) -> str:
    if total > 15:
        return f"+{total - 15} additional {overflow_label} not shown."
    if total == 0:
        return empty_message
    return ""


def _coerce_retry_minutes(retry_after_minutes: int) -> int:
    if isinstance(retry_after_minutes, bool):
        return 1
    try:
        return min(max(1, int(retry_after_minutes)), 1_000_000)
    except (TypeError, ValueError):
        return 1


def _resolve_timezone(raw_tz: Any) -> str:
    cleaned = _truncate(str(raw_tz), 80) if raw_tz else ""
    return cleaned if cleaned else "UTC"


__all__ = [
    "_build_strategy_section",
    "_coerce_retry_minutes",
    "_format_schedule_bullet",
    "_resolve_timezone",
    "_schedule_overflow_note",
    "_summarize_watchlist",
]
