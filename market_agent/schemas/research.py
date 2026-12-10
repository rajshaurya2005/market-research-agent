from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import Field, field_validator

from market_agent.core.constants import MAX_URL_LENGTH
from market_agent.net_safety import validate_public_https_url
from market_agent.schemas.validators import (
    StrictFloatNoBool,
    _StrictModel,
    _validate_non_empty_str_list,
    _validate_ticker_symbol,
)

_MAX_PRICE_THRESHOLDS = 50
_VALID_MODEL_TIERS = frozenset({"fast", "standard", "deep"})
_VALID_THINKING_LEVELS = frozenset({"low", "medium", "high"})
_VALID_ROUTE_TIERS = frozenset({"tier_0b", "tier_1", "tier_2"})

SpecialistBucket = Literal["equities_metals", "crypto", "macro_topics", "catalysts_synthesis"]
ModelTier = Literal["fast", "standard", "deep"]
ThinkingLevel = Literal["low", "medium", "high"]
RouteTier = Literal["tier_0b", "tier_1", "tier_2"]


def _validate_positive_finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite positive number.")
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError(f"{label} must be a finite positive number.")
    return num


def _validate_price_map(value: dict[str, float]) -> dict[str, float]:
    if len(value) > _MAX_PRICE_THRESHOLDS:
        raise ValueError(f"Price threshold map allows at most {_MAX_PRICE_THRESHOLDS} entries.")
    normalized: dict[str, float] = {}
    for raw_sym, raw_price in value.items():
        sym = _validate_ticker_symbol(raw_sym).upper()
        if sym in normalized:
            raise ValueError(f"Duplicate symbol '{sym}' in price threshold map.")
        normalized[sym] = _validate_positive_finite(raw_price, f"Price threshold for '{sym}'")
    return normalized


def _normalize_http_url(raw: Any) -> str:
    cleaned = validate_public_https_url(
        raw,
        allow_http=True,
        max_length=MAX_URL_LENGTH,
        resolve_dns=False,
    )
    parts = urlsplit(cleaned)
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, parts.fragment)
    )


def _normalize_cited_urls(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for item in values:
        norm = _normalize_http_url(item)
        if norm not in seen:
            seen.add(norm)
            deduped.append(norm)
    return deduped


class AlertThresholds(_StrictModel):
    pct_change_1d: StrictFloatNoBool | None = Field(default=None, gt=0.0, le=100.0)
    price_above: dict[str, StrictFloatNoBool] = Field(default_factory=dict)
    price_below: dict[str, StrictFloatNoBool] = Field(default_factory=dict)
    catalyst_threshold: StrictFloatNoBool = Field(default=0.7, ge=0.1, le=0.99)

    @field_validator("price_above", "price_below")
    @classmethod
    def _check_price_maps(cls, value: dict[str, float]) -> dict[str, float]:
        return _validate_price_map(value)


class SpecialistDigest(_StrictModel):
    bucket: SpecialistBucket
    summary: str = Field(max_length=2000)
    key_moves: list[str] = Field(default_factory=list, max_length=25)
    catalysts: list[str] = Field(default_factory=list, max_length=25)
    risks: list[str] = Field(default_factory=list, max_length=25)
    cited_urls: list[str] = Field(default_factory=list, max_length=50)
    grounded: bool = True

    @field_validator("key_moves", "catalysts", "risks")
    @classmethod
    def _check_bullet_lists(cls, value: list[str]) -> list[str]:
        return _validate_non_empty_str_list(value, max_item_length=400)

    @field_validator("cited_urls")
    @classmethod
    def _check_cited_urls(cls, value: list[str]) -> list[str]:
        return _normalize_cited_urls(value)


@dataclass(frozen=True)
class ModelSelection:
    tier: ModelTier
    model_spec: str
    thinking_level: ThinkingLevel
    max_output_tokens: int
    fallback_chain: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if self.tier not in _VALID_MODEL_TIERS:
            raise ValueError(f"Invalid model tier '{self.tier}'.")
        if self.thinking_level not in _VALID_THINKING_LEVELS:
            raise ValueError(f"Invalid thinking_level '{self.thinking_level}'.")
        if not isinstance(self.model_spec, str) or not self.model_spec.strip():
            raise ValueError("model_spec must be a non-empty string.")
        if isinstance(self.max_output_tokens, bool) or self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be a positive integer.")


@dataclass(frozen=True)
class PrefetchBundle:
    prices: dict[str, dict[str, Any]] = field(default_factory=dict)
    crypto: dict[str, dict[str, Any]] = field(default_factory=dict)
    news_items: list[dict[str, Any]] = field(default_factory=list)
    rss_items: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    compact_text: str = ""


@dataclass(frozen=True)
class AlertCheckResult:
    triggered: bool
    numeric_triggers: list[str] = field(default_factory=list)
    catalyst_triggers: list[str] = field(default_factory=list)
    jev_outage: bool = False
    reason: str = ""


@dataclass(frozen=True)
class RouteDecision:
    tier: RouteTier
    reason: str
    tools: tuple[str, ...]
    synth_model: ModelSelection
    worker_models: dict[str, ModelSelection] = field(default_factory=dict)
    allow_web_search: bool = False
    untrusted_pinned: bool = False
    effective_scope: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tier not in _VALID_ROUTE_TIERS:
            raise ValueError(f"Invalid route tier '{self.tier}'.")


@dataclass(frozen=True)
class MapReduceResult:
    digests: list[SpecialistDigest] = field(default_factory=list)
    worker_tokens: int = 0
    failed_buckets: list[str] = field(default_factory=list)
    fallback_slices: list[str] = field(default_factory=list)


__all__ = [
    "AlertCheckResult",
    "AlertThresholds",
    "MapReduceResult",
    "ModelSelection",
    "ModelTier",
    "PrefetchBundle",
    "RouteDecision",
    "RouteTier",
    "SpecialistBucket",
    "SpecialistDigest",
    "ThinkingLevel",
]
