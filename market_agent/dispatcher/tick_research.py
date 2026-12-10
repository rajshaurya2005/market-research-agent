from __future__ import annotations

import inspect
from typing import Any, Callable

from strands.types.agent import Limits

from market_agent.dispatcher.agent_factory import build_agent
from market_agent.dispatcher.config import ExecutionBudgetHook, resolve_dispatcher_attr
from market_agent.dispatcher.tick_triage import TickContext
from market_agent.research import (
    RETRYABLE_MODEL_ERRORS,
    compute_synth_token_budget,
    evaluate_alert_triggers,
    format_map_reduce_brief,
    is_retryable_model_error,
    prefetch_research_bundle,
    route_tick,
    run_map_reduce,
    select_synth_model,
    select_tools_for_mode,
    step_down_selection,
)
from market_agent.schemas.research import AlertCheckResult, ModelSelection, PrefetchBundle, RouteDecision
from market_agent.tools import is_untrusted_review

TIER_1_MAX_TURNS = 4
TIER_1_TOTAL_TOKENS = 18000
TIER_2_MAX_TURNS = 18
TIER_2_TOTAL_TOKENS_CAP = 48000
TIER_2_SYNTH_TOKENS_FLOOR = 12000

_RESEARCH_TOOL_NAMES = frozenset(
    {"get_market_snapshot", "get_ticker_news", "get_topic_news", "get_crypto_pulse", "web_search"}
)
_SCOPE_PREFETCH_KEYS = ("tickers", "crypto", "crypto_ids", "spot_metals", "topics", "news_feeds")
_PROFILE_SUMMARY_MAX_CHARS = 600


def _callable_accepts_kwarg(fn: Callable[..., Any], kwarg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    accepted = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == kwarg_name and param.kind in accepted:
            return True
    return False


def _has_prefetchable_scope(scope: dict[str, Any]) -> bool:
    return any(bool(scope.get(key)) for key in _SCOPE_PREFETCH_KEYS)


def _extract_ticker_names(raw_tickers: Any) -> list[str]:
    if not isinstance(raw_tickers, list):
        return []
    out: list[str] = []
    for item in raw_tickers:
        if isinstance(item, dict) and item.get("symbol"):
            out.append(str(item["symbol"]).strip())
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _format_tracking_summary(tracking: dict[str, Any]) -> list[str]:
    parts: list[str] = []
    tickers = _extract_ticker_names(tracking.get("tickers"))
    if tickers:
        parts.append("Tickers: " + ", ".join(tickers[:15]))
    for key, label in (("crypto_ids", "Crypto"), ("spot_metals", "Metals"), ("topics", "Topics")):
        vals = tracking.get(key)
        if isinstance(vals, list) and vals:
            parts.append(f"{label}: " + ", ".join(str(v).strip() for v in vals[:10] if str(v).strip()))
    return parts


def _build_profile_summary(profile: dict[str, Any]) -> str:
    strategy = profile.get("strategy") if isinstance(profile.get("strategy"), dict) else {}
    tracking = profile.get("tracking") if isinstance(profile.get("tracking"), dict) else {}
    parts: list[str] = []
    notes = str(strategy.get("notes") or "").strip()
    if notes:
        parts.append(f"Strategy: {notes}")
    styles = strategy.get("styles")
    if isinstance(styles, list) and styles:
        parts.append("Styles: " + ", ".join(str(s).strip() for s in styles[:5] if str(s).strip()))
    parts.extend(_format_tracking_summary(tracking))
    summary = " | ".join(parts).strip()
    return summary[:_PROFILE_SUMMARY_MAX_CHARS] if summary else "General financial watchlist"


def _append_alert_triggers(prompt: str, alert_result: AlertCheckResult) -> str:
    lines = ["ALERT TRIGGERS FIRED:"]
    if alert_result.reason:
        lines.append(f"- Reason: {alert_result.reason}")
    lines.extend(f"- Numeric trigger: {item}" for item in alert_result.numeric_triggers)
    lines.extend(f"- Catalyst trigger: {item}" for item in alert_result.catalyst_triggers)
    return f"{prompt}\n\n" + "\n".join(lines)


def _append_prefetched_context(prompt: str, bundle: PrefetchBundle | None) -> str:
    if bundle is None or not bundle.compact_text.strip():
        return prompt
    return (
        f"{prompt}\n\n"
        "PREFETCHED MARKET & NEWS CONTEXT (verified tool outputs for this run):\n"
        f"{bundle.compact_text.strip()}"
    )


def _escalate_alert_decision(decision: RouteDecision) -> RouteDecision:
    scope = decision.effective_scope
    asset_count = (
        len(scope.get("tickers") or [])
        + len(scope.get("crypto") or [])
        + len(scope.get("spot_metals") or [])
    )
    allow_web = (not decision.untrusted_pinned) and bool(str(scope.get("instructions") or "").strip())
    synth = select_synth_model(asset_count, 0.0, False, False, False, untrusted=decision.untrusted_pinned)
    tools = select_tools_for_mode("tier_1", allow_web, False, decision.untrusted_pinned)
    return RouteDecision(
        tier="tier_1",
        reason="tier_0b_alert_escalated",
        tools=tools,
        synth_model=synth,
        worker_models={},
        allow_web_search=allow_web,
        untrusted_pinned=decision.untrusted_pinned,
        effective_scope=scope,
    )


def _build_agent_kwargs(
    agent_builder: Callable[..., Any],
    ctx: TickContext,
    selection: ModelSelection,
    decision: RouteDecision,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"session_id": ctx.resolved_session, "use_session": ctx.use_session}
    optional: dict[str, Any] = {
        "budget_hook": ExecutionBudgetHook.for_tier(decision.tier, allow_web_search=decision.allow_web_search),
        "tools_override": decision.tools,
        "model_spec": selection.model_spec,
        "thinking_level": selection.thinking_level,
        "max_output_tokens": selection.max_output_tokens,
    }
    for key, value in optional.items():
        if _callable_accepts_kwarg(agent_builder, key):
            kwargs[key] = value
    return kwargs


def _run_single_agent(
    agent_builder: Callable[..., Any],
    ctx: TickContext,
    prompt: str,
    selection: ModelSelection,
    decision: RouteDecision,
    *,
    turns: int,
    total_tokens: int,
) -> None:
    kwargs = _build_agent_kwargs(agent_builder, ctx, selection, decision)
    limits = Limits(turns=turns, total_tokens=total_tokens, output_tokens=selection.max_output_tokens)
    with agent_builder(**kwargs) as agent:
        if _callable_accepts_kwarg(agent, "limits"):
            agent(prompt, limits=limits)
        else:
            agent(prompt)


def _invoke_with_fallback(
    ctx: TickContext,
    prompt: str,
    selection: ModelSelection,
    decision: RouteDecision,
    *,
    turns: int,
    total_tokens: int,
) -> None:
    agent_builder = resolve_dispatcher_attr("build_agent", build_agent)
    step_down_fn = resolve_dispatcher_attr("step_down_selection", step_down_selection)
    try:
        _run_single_agent(agent_builder, ctx, prompt, selection, decision, turns=turns, total_tokens=total_tokens)
    except RETRYABLE_MODEL_ERRORS as exc:
        if not is_retryable_model_error(exc):
            raise
        fallback = step_down_fn(selection)
        if fallback is None:
            raise
        _run_single_agent(agent_builder, ctx, prompt, fallback, decision, turns=turns, total_tokens=total_tokens)


def _execute_tier_0b(ctx: TickContext, prompt: str, decision: RouteDecision) -> None:
    prefetch_fn = resolve_dispatcher_attr("prefetch_research_bundle", prefetch_research_bundle)
    alert_fn = resolve_dispatcher_attr("evaluate_alert_triggers", evaluate_alert_triggers)
    bundle = prefetch_fn(decision.effective_scope)
    alert_result = alert_fn(bundle, ctx.due_schedules, _build_profile_summary(ctx.profile))
    if not alert_result.triggered:
        return
    escalated = _escalate_alert_decision(decision)
    escalated_prompt = _append_alert_triggers(prompt, alert_result)
    _execute_tier_1(ctx, escalated_prompt, escalated, prefetched_bundle=bundle)


def _execute_tier_1(
    ctx: TickContext,
    prompt: str,
    decision: RouteDecision,
    *,
    prefetched_bundle: PrefetchBundle | None = None,
) -> None:
    is_settings_only = not any(t in decision.tools for t in _RESEARCH_TOOL_NAMES)
    bundle = prefetched_bundle
    if bundle is None and not is_settings_only and _has_prefetchable_scope(decision.effective_scope):
        bundle = resolve_dispatcher_attr("prefetch_research_bundle", prefetch_research_bundle)(
            decision.effective_scope
        )
    full_prompt = _append_prefetched_context(prompt, bundle)
    _invoke_with_fallback(
        ctx, full_prompt, decision.synth_model, decision, turns=TIER_1_MAX_TURNS, total_tokens=TIER_1_TOTAL_TOKENS
    )


def _execute_tier_2(ctx: TickContext, prompt: str, decision: RouteDecision) -> None:
    prefetch_fn = resolve_dispatcher_attr("prefetch_research_bundle", prefetch_research_bundle)
    mr_fn = resolve_dispatcher_attr("run_map_reduce", run_map_reduce)
    step_down_fn = resolve_dispatcher_attr("step_down_selection", step_down_selection)
    budget_fn = resolve_dispatcher_attr("compute_synth_token_budget", compute_synth_token_budget)
    brief_fn = resolve_dispatcher_attr("format_map_reduce_brief", format_map_reduce_brief)

    bundle = prefetch_fn(decision.effective_scope)
    mr_result = mr_fn(bundle, decision.effective_scope, decision.worker_models, step_down_fn=step_down_fn)
    synth_tokens = budget_fn(
        mr_result.worker_tokens, total_cap=TIER_2_TOTAL_TOKENS_CAP, floor=TIER_2_SYNTH_TOKENS_FLOOR
    )
    brief_text = brief_fn(mr_result).strip()
    full_prompt = (
        f"{prompt}\n\nSPECIALIST RESEARCH BRIEF (grounded digests for synthesis):\n{brief_text}"
        if brief_text
        else _append_prefetched_context(prompt, bundle)
    )
    _invoke_with_fallback(
        ctx, full_prompt, decision.synth_model, decision, turns=TIER_2_MAX_TURNS, total_tokens=synth_tokens
    )


def execute_routed_tick(ctx: TickContext, prompt: str) -> None:
    route_fn = resolve_dispatcher_attr("route_tick", route_tick)
    untrusted_fn = resolve_dispatcher_attr("is_untrusted_review", is_untrusted_review)
    decision = route_fn(
        ctx.profile,
        ctx.due_schedules,
        ctx.llm_emails,
        triage_meta=ctx.triage_meta,
        untrusted=bool(untrusted_fn()),
    )
    if decision.tier == "tier_0b":
        _execute_tier_0b(ctx, prompt, decision)
    elif decision.tier == "tier_2":
        _execute_tier_2(ctx, prompt, decision)
    else:
        _execute_tier_1(ctx, prompt, decision)


__all__ = [
    "TIER_1_MAX_TURNS",
    "TIER_1_TOTAL_TOKENS",
    "TIER_2_MAX_TURNS",
    "TIER_2_SYNTH_TOKENS_FLOOR",
    "TIER_2_TOTAL_TOKENS_CAP",
    "_callable_accepts_kwarg",
    "execute_routed_tick",
]
