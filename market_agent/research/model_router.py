from __future__ import annotations

import os
from typing import Sequence

from market_agent.core.constants import DEFAULT_MODEL
from market_agent.schemas.research import ModelSelection, ModelTier, ThinkingLevel

_ENV_BASE_MODEL = "MARKET_AGENT_MODEL"
_ENV_FAST_MODEL = "MARKET_AGENT_MODEL_FAST"
_ENV_STANDARD_MODEL = "MARKET_AGENT_MODEL_STANDARD"
_ENV_DEEP_MODEL = "MARKET_AGENT_MODEL_DEEP"
_ENV_ALLOWED_MODELS = "MARKET_AGENT_ALLOWED_MODELS"

_NEAREST_TIER_ORDER: dict[ModelTier, tuple[ModelTier, ...]] = {
    "fast": ("fast", "standard", "deep"),
    "standard": ("standard", "fast", "deep"),
    "deep": ("deep", "standard", "fast"),
}

_STEP_DOWN_CANDIDATES: dict[ModelTier, tuple[ModelTier, ...]] = {
    "deep": ("standard", "fast"),
    "standard": ("fast",),
    "fast": (),
}

_STEP_DOWN_TIER: dict[ModelTier, ModelTier] = {
    "deep": "standard",
    "standard": "fast",
    "fast": "fast",
}


def _clean_env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def parse_allowed_models() -> tuple[str, ...]:
    raw = _clean_env(_ENV_ALLOWED_MODELS)
    if not raw:
        return ()
    seen: set[str] = set()
    allowed: list[str] = []
    for part in raw.split(","):
        model = part.strip()
        if model and model not in seen:
            seen.add(model)
            allowed.append(model)
    return tuple(allowed)


def resolve_tier_models() -> dict[ModelTier, str]:
    base = _clean_env(_ENV_BASE_MODEL) or DEFAULT_MODEL
    fast = _clean_env(_ENV_FAST_MODEL) or base
    standard = _clean_env(_ENV_STANDARD_MODEL) or fast
    deep = _clean_env(_ENV_DEEP_MODEL) or standard
    return {"fast": fast, "standard": standard, "deep": deep}


def _dedupe_models(candidates: Sequence[str], exclude: str = "") -> tuple[str, ...]:
    seen: set[str] = set()
    if exclude:
        seen.add(exclude)
    out: list[str] = []
    for model in candidates:
        cleaned = model.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return tuple(out)


def _pick_model_and_fallbacks(
    tier: ModelTier,
    tier_models: dict[ModelTier, str],
    allowed: tuple[str, ...],
) -> tuple[str, tuple[str, ...]]:
    step_models = [tier_models[t] for t in _STEP_DOWN_CANDIDATES[tier]]
    if not allowed:
        primary = tier_models[tier]
        return primary, _dedupe_models(step_models, exclude=primary)
    allowed_set = set(allowed)
    nearest = [tier_models[t] for t in _NEAREST_TIER_ORDER[tier]]
    primary = next((m for m in nearest if m in allowed_set), allowed[0])
    filtered_fallbacks = [m for m in step_models if m in allowed_set]
    return primary, _dedupe_models(filtered_fallbacks, exclude=primary)


def _build_selection(
    tier: ModelTier,
    thinking_level: ThinkingLevel,
    max_output_tokens: int,
    reason: str,
) -> ModelSelection:
    tier_models = resolve_tier_models()
    allowed = parse_allowed_models()
    model_spec, fallbacks = _pick_model_and_fallbacks(tier, tier_models, allowed)
    return ModelSelection(
        tier=tier,
        model_spec=model_spec,
        thinking_level=thinking_level,
        max_output_tokens=max_output_tokens,
        fallback_chain=fallbacks,
        reason=reason,
    )


def _is_small_tier_1(asset_count: int, deep_score: float, multi_question: bool) -> bool:
    return asset_count <= 4 and deep_score < 0.4 and not multi_question


def select_synth_model(
    asset_count: int,
    deep_score: float,
    settings_only: bool,
    multi_question: bool,
    is_tier_2: bool,
    untrusted: bool = False,
) -> ModelSelection:
    if untrusted:
        cap = 2048 if settings_only else 4096
        return _build_selection("fast", "low", min(cap, 4096), "untrusted_pin")
    if is_tier_2:
        thinking: ThinkingLevel = "high" if deep_score >= 0.7 else "medium"
        return _build_selection("deep", thinking, 8192, "tier_2_synth")
    if settings_only:
        return _build_selection("fast", "low", 2048, "settings_only")
    if _is_small_tier_1(asset_count, deep_score, multi_question):
        return _build_selection("fast", "low", 4096, "small_tier_1")
    std_thinking: ThinkingLevel = "medium" if (deep_score >= 0.45 or multi_question) else "low"
    return _build_selection("standard", std_thinking, 4096, "standard_tier_1")


def select_worker_models(
    buckets: Sequence[str],
    deep_score: float,
    untrusted: bool = False,
) -> dict[str, ModelSelection]:
    selections: dict[str, ModelSelection] = {}
    for bucket in buckets:
        upgrade = bucket == "catalysts_synthesis" and deep_score >= 0.8 and not untrusted
        tier: ModelTier = "standard" if upgrade else "fast"
        reason = "worker_catalysts_upgrade" if upgrade else "worker_fast"
        selections[bucket] = _build_selection(tier, "low", 1024, reason)
    return selections


def step_down_selection(selection: ModelSelection) -> ModelSelection | None:
    for idx, candidate in enumerate(selection.fallback_chain):
        cleaned = candidate.strip()
        if not cleaned or cleaned == selection.model_spec:
            continue
        remaining = _dedupe_models(
            [m for m in selection.fallback_chain[idx + 1 :] if m != selection.model_spec],
            exclude=cleaned,
        )
        next_reason = f"{selection.reason}:step_down" if selection.reason else "step_down"
        return ModelSelection(
            tier=_STEP_DOWN_TIER[selection.tier],
            model_spec=cleaned,
            thinking_level="low",
            max_output_tokens=selection.max_output_tokens,
            fallback_chain=remaining,
            reason=next_reason,
        )
    return None


__all__ = [
    "parse_allowed_models",
    "resolve_tier_models",
    "select_synth_model",
    "select_worker_models",
    "step_down_selection",
]
