from __future__ import annotations

from typing import Any

from strands.models import Model

from market_agent.research.model_errors import (
    RETRYABLE_MODEL_ERRORS,
    RETRYABLE_STATUS_CODES,
    is_retryable_model_error,
)
from market_agent.research.model_providers import (
    PROVIDER_BUILDERS,
    SUPPORTED_PROVIDERS,
    ProviderBuildOptions,
    normalize_provider,
    resolve_temperature,
)

DEFAULT_PROVIDER = "google"
VALID_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high"})


def parse_model_spec(model_spec: str) -> tuple[str, str]:
    if not isinstance(model_spec, str) or not model_spec.strip():
        raise ValueError("model_spec must be a non-empty string.")
    cleaned = model_spec.strip()
    if "/" not in cleaned:
        return DEFAULT_PROVIDER, cleaned
    raw_provider, raw_model_id = cleaned.split("/", 1)
    provider = normalize_provider(raw_provider)
    model_id = raw_model_id.strip()
    if not provider or not model_id:
        raise ValueError(f"Invalid model_spec '{model_spec}': expected '<provider>/<model_id>'.")
    return provider, model_id


def _validate_thinking_level(thinking_level: str | None) -> str | None:
    if thinking_level is None:
        return None
    level = str(thinking_level).strip().lower()
    if level not in VALID_THINKING_LEVELS:
        raise ValueError(f"Invalid thinking_level '{thinking_level}'.")
    return level


def _validate_max_output_tokens(max_output_tokens: int | None) -> int | None:
    if max_output_tokens is None:
        return None
    if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be a positive integer.")
    return max_output_tokens


def build_model(
    model_spec: str,
    *,
    thinking_level: str | None = None,
    max_output_tokens: int | None = None,
    api_key: str | None = None,
    model_cls: type[Any] | None = None,
    temperature: float | None = None,
) -> Model:
    provider, model_id = parse_model_spec(model_spec)
    builder = PROVIDER_BUILDERS.get(provider)
    if builder is None:
        supported = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ValueError(f"Unsupported model provider '{provider}' in '{model_spec}'. Supported: {supported}.")
    opts = ProviderBuildOptions(
        thinking_level=_validate_thinking_level(thinking_level),
        max_output_tokens=_validate_max_output_tokens(max_output_tokens),
        api_key=api_key,
        temperature=resolve_temperature(temperature),
        model_cls=model_cls,
    )
    return builder(model_id, opts)


def build_gemini_model(
    model_spec: str,
    thinking_level: str = "low",
    max_output_tokens: int = 4096,
    api_key: str | None = None,
    *,
    model_cls: type[Any] | None = None,
) -> Model:
    provider, _ = parse_model_spec(model_spec)
    if provider != DEFAULT_PROVIDER:
        raise ValueError(f"Unsupported Gemini provider '{provider}' in '{model_spec}'.")
    level = _validate_thinking_level(str(thinking_level or ""))
    tokens = _validate_max_output_tokens(max_output_tokens)
    return build_model(
        model_spec,
        thinking_level=level,
        max_output_tokens=tokens,
        api_key=api_key,
        model_cls=model_cls,
    )


__all__ = [
    "DEFAULT_PROVIDER",
    "RETRYABLE_MODEL_ERRORS",
    "RETRYABLE_STATUS_CODES",
    "SUPPORTED_PROVIDERS",
    "VALID_THINKING_LEVELS",
    "build_gemini_model",
    "build_model",
    "is_retryable_model_error",
    "parse_model_spec",
]
