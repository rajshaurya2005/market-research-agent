from __future__ import annotations

from market_agent.research.alerts import evaluate_alert_triggers
from market_agent.research.map_reduce import (
    BUCKET_ORDER,
    BUCKET_SLICE_MAX_CHARS,
    FALLBACK_SLICE_MAX_CHARS,
    MAX_BUCKETS,
    MAX_DEPTH,
    WORKER_MAX_TURNS,
    WORKER_STRUCTURED_OUTPUT_ATTEMPTS,
    WORKER_TOTAL_TOKENS,
    compute_synth_token_budget,
    extract_bundle_urls,
    format_map_reduce_brief,
    ground_digest_urls,
    partition_bundle_into_buckets,
    run_map_reduce,
)
from market_agent.research.model_factory import (
    DEFAULT_PROVIDER,
    RETRYABLE_MODEL_ERRORS,
    RETRYABLE_STATUS_CODES,
    SUPPORTED_PROVIDERS,
    VALID_THINKING_LEVELS,
    build_gemini_model,
    build_model,
    is_retryable_model_error,
    parse_model_spec,
)
from market_agent.research.model_router import (
    parse_allowed_models,
    resolve_tier_models,
    select_synth_model,
    select_worker_models,
    step_down_selection,
)
from market_agent.research.prefetch import (
    format_prefetch_bundle,
    prefetch_research_bundle,
)
from market_agent.research.router import (
    resolve_effective_scope,
    route_tick,
    select_tools_for_mode,
)

__all__ = [
    "BUCKET_ORDER",
    "BUCKET_SLICE_MAX_CHARS",
    "DEFAULT_PROVIDER",
    "FALLBACK_SLICE_MAX_CHARS",
    "MAX_BUCKETS",
    "MAX_DEPTH",
    "RETRYABLE_MODEL_ERRORS",
    "RETRYABLE_STATUS_CODES",
    "SUPPORTED_PROVIDERS",
    "VALID_THINKING_LEVELS",
    "WORKER_MAX_TURNS",
    "WORKER_STRUCTURED_OUTPUT_ATTEMPTS",
    "WORKER_TOTAL_TOKENS",
    "build_gemini_model",
    "build_model",
    "compute_synth_token_budget",
    "evaluate_alert_triggers",
    "extract_bundle_urls",
    "format_map_reduce_brief",
    "format_prefetch_bundle",
    "ground_digest_urls",
    "is_retryable_model_error",
    "parse_allowed_models",
    "parse_model_spec",
    "partition_bundle_into_buckets",
    "prefetch_research_bundle",
    "resolve_effective_scope",
    "resolve_tier_models",
    "route_tick",
    "run_map_reduce",
    "select_synth_model",
    "select_tools_for_mode",
    "select_worker_models",
    "step_down_selection",
]
