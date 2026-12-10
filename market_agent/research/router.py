from __future__ import annotations

from typing import Any

from market_agent.research.model_router import select_synth_model, select_worker_models
from market_agent.schemas.research import RouteDecision, RouteTier
from market_agent.tools import ALL_AGENT_TOOLS

_VALID_TOOL_NAMES: frozenset[str] = frozenset(t.tool_name for t in ALL_AGENT_TOOLS)
_SETTINGS_TOOLS: tuple[str, ...] = (
    "read_profile", "update_profile", "remove_from_profile",
    "upsert_schedule", "remove_schedule", "send_email", "check_inbox", "mark_emails_processed",
)
_TIER_1_TOOLS: tuple[str, ...] = (
    *_SETTINGS_TOOLS[:5], "get_market_snapshot", "get_topic_news", "get_ticker_news", "get_crypto_pulse", *_SETTINGS_TOOLS[5:],
)
_TIER_2_TOOLS: tuple[str, ...] = (*_SETTINGS_TOOLS[:5], "get_ticker_news", *_SETTINGS_TOOLS[5:])


def _dedupe_strings(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        item = str(raw).strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_tickers(raw_tickers: Any) -> list[str]:
    if not isinstance(raw_tickers, list):
        return []
    symbols: list[str] = []
    for item in raw_tickers:
        if isinstance(item, dict) and item.get("symbol"):
            symbols.append(str(item["symbol"]))
        elif isinstance(item, str) and item.strip():
            symbols.append(item)
    return _dedupe_strings(symbols)


def _dedupe_feeds(raw_feeds: list[Any]) -> list[Any]:
    seen: set[str] = set()
    out: list[Any] = []
    for item in raw_feeds:
        key = str(item.get("url") or "").strip() if isinstance(item, dict) else str(item).strip()
        if key and key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _scope_dict(schedule: Any) -> dict[str, Any] | None:
    scope = schedule.get("scope") if isinstance(schedule, dict) else None
    if not isinstance(scope, dict):
        scope = scope.model_dump() if hasattr(scope, "model_dump") else None
    if not isinstance(scope, dict):
        return None
    return scope if any(v.strip() if isinstance(v, str) else bool(v) for v in scope.values()) else None


def _as_list(data: dict[str, Any], *keys: str) -> list[Any]:
    for key in keys:
        val = data.get(key)
        if isinstance(val, list) and val:
            return val
    return []


def _collect_schedule_fields(due_schedules: list[dict[str, Any]]) -> tuple[dict[str, list[Any]], bool]:
    merged: dict[str, list[Any]] = {
        "tickers": [], "crypto": [], "spot_metals": [], "topics": [], "news_feeds": [], "instructions": [],
    }
    has_unscoped = False
    for sched in due_schedules:
        scope = _scope_dict(sched)
        if scope is None:
            has_unscoped = True
            continue
        merged["tickers"].extend(_extract_tickers(scope.get("tickers")))
        merged["crypto"].extend(_as_list(scope, "crypto_ids", "crypto"))
        merged["spot_metals"].extend(_as_list(scope, "spot_metals"))
        merged["topics"].extend(_as_list(scope, "topics"))
        merged["news_feeds"].extend(_as_list(scope, "news_feeds"))
        instr = str(scope.get("instructions") or "").strip()
        if instr:
            merged["instructions"].append(instr)
    return merged, has_unscoped


def _merge_field(sched_vals: list[Any], profile_vals: list[Any], unscoped: bool, dedupe_fn: Any) -> list[Any]:
    if not sched_vals:
        return dedupe_fn(profile_vals)
    return dedupe_fn(profile_vals + sched_vals if unscoped else sched_vals)


def resolve_effective_scope(
    profile: dict[str, Any], due_schedules: list[dict[str, Any]], llm_emails: list[dict[str, Any]],
) -> dict[str, Any]:
    _ = llm_emails
    raw_tracking = profile.get("tracking") if isinstance(profile, dict) else None
    tracking = raw_tracking if isinstance(raw_tracking, dict) else {}
    sched, unscoped = _collect_schedule_fields(due_schedules)
    return {
        "tickers": _merge_field(sched["tickers"], _extract_tickers(tracking.get("tickers")), unscoped, _dedupe_strings),
        "crypto": _merge_field(sched["crypto"], _as_list(tracking, "crypto_ids", "crypto"), unscoped, _dedupe_strings),
        "spot_metals": _merge_field(sched["spot_metals"], _as_list(tracking, "spot_metals"), unscoped, _dedupe_strings),
        "topics": _merge_field(sched["topics"], _as_list(tracking, "topics"), unscoped, _dedupe_strings),
        "news_feeds": _merge_field(sched["news_feeds"], _as_list(tracking, "news_feeds"), unscoped, _dedupe_feeds),
        "instructions": "\n".join(_dedupe_strings(sched["instructions"])),
    }


def select_tools_for_mode(tier: str, allow_web_search: bool, settings_only: bool, untrusted: bool) -> tuple[str, ...]:
    if tier == "tier_0b":
        return ()
    if settings_only:
        candidates = list(_SETTINGS_TOOLS)
    else:
        candidates = list(_TIER_2_TOOLS if (tier == "tier_2" and not untrusted) else _TIER_1_TOOLS)
        if allow_web_search and not untrusted:
            candidates.append("web_search")
    return tuple(name for name in candidates if name in _VALID_TOOL_NAMES)


def _float_signal(meta: dict[str, Any], primary: str, fallback: str) -> float:
    raw = meta.get(primary, meta.get(fallback, 0.0))
    if isinstance(raw, bool):
        return 1.0 if raw else 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def _bool_signal(meta: dict[str, Any], primary: str, fallback: str, threshold: float) -> bool:
    raw = meta.get(primary, meta.get(fallback, False))
    return raw if isinstance(raw, bool) else _float_signal(meta, primary, fallback) >= threshold


def _active_buckets(scope: dict[str, Any]) -> list[str]:
    buckets: list[str] = []
    if scope["tickers"] or scope["spot_metals"]:
        buckets.append("equities_metals")
    if scope["crypto"]:
        buckets.append("crypto")
    if scope["topics"] or scope["news_feeds"]:
        buckets.append("macro_topics")
    buckets.append("catalysts_synthesis")
    return buckets


def _is_alert_only(due_schedules: list[dict[str, Any]], llm_emails: list[dict[str, Any]]) -> bool:
    return not llm_emails and bool(due_schedules) and all(isinstance(s, dict) and bool(s.get("alert_only")) for s in due_schedules)


def _wants_tier_2(scope: dict[str, Any], deep_score: float, settings_only: bool) -> bool:
    if settings_only:
        return False
    tickers_n = len(scope["tickers"])
    topics_feeds_n = len(scope["topics"]) + len(scope["news_feeds"])
    total = tickers_n + len(scope["crypto"]) + len(scope["spot_metals"]) + topics_feeds_n
    return tickers_n > 8 or topics_feeds_n > 5 or total > 12 or deep_score >= 0.7


def _allow_web_search(untrusted: bool, settings_only: bool, llm_emails: list[dict[str, Any]], instructions: str, deep_score: float) -> bool:
    return not untrusted and not settings_only and (bool(llm_emails) or bool(instructions) or deep_score >= 0.7)


def _parse_triage(meta: dict[str, Any] | None, due_schedules: list[dict[str, Any]], llm_emails: list[dict[str, Any]]) -> tuple[float, bool, bool]:
    src = meta if isinstance(meta, dict) else {}
    deep_score = _float_signal(src, "triage_deep_research", "deep_score")
    settings_only = bool(llm_emails) and not due_schedules and _bool_signal(src, "triage_settings_only", "settings_only", 0.7)
    return deep_score, settings_only, _bool_signal(src, "triage_multi_question", "multi_question", 0.6)


def route_tick(
    profile: dict[str, Any], due_schedules: list[dict[str, Any]], llm_emails: list[dict[str, Any]],
    triage_meta: dict[str, Any] | None = None, untrusted: bool = False,
) -> RouteDecision:
    is_untrusted = untrusted or any(isinstance(e, dict) and e.get("security_status") == "untrusted_review" for e in llm_emails)
    scope = resolve_effective_scope(profile, due_schedules, llm_emails)
    asset_count = len(scope["tickers"]) + len(scope["crypto"]) + len(scope["spot_metals"])
    if _is_alert_only(due_schedules, llm_emails):
        synth = select_synth_model(0, 0.0, False, False, False, untrusted=is_untrusted)
        return RouteDecision(tier="tier_0b", reason="alert_only_schedule", tools=(), synth_model=synth, worker_models={}, allow_web_search=False, untrusted_pinned=is_untrusted, effective_scope=scope)
    deep_score, settings_only, multi_q = _parse_triage(triage_meta, due_schedules, llm_emails)
    wants_t2 = _wants_tier_2(scope, deep_score, settings_only)
    tier: RouteTier = "tier_2" if (wants_t2 and not is_untrusted) else "tier_1"
    allow_web = _allow_web_search(is_untrusted, settings_only, llm_emails, scope["instructions"], deep_score)
    synth = select_synth_model(asset_count, deep_score, settings_only, multi_q, tier == "tier_2", is_untrusted)
    workers = select_worker_models(_active_buckets(scope), deep_score, is_untrusted) if tier == "tier_2" else {}
    reason = "untrusted_downgraded_tier_1" if (is_untrusted and wants_t2) else f"routed_{tier}"
    return RouteDecision(tier=tier, reason=reason, tools=select_tools_for_mode(tier, allow_web, settings_only, is_untrusted), synth_model=synth, worker_models=workers, allow_web_search=allow_web, untrusted_pinned=is_untrusted, effective_scope=scope)


__all__ = ["resolve_effective_scope", "route_tick", "select_tools_for_mode"]
