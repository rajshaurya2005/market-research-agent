from __future__ import annotations

from typing import Any

from google.genai import errors as genai_errors
from strands.models.gemini import GeminiModel
from strands.types.exceptions import ModelThrottledException

DEFAULT_PROVIDER = "google"
VALID_THINKING_LEVELS = frozenset({"low", "medium", "high"})
RETRYABLE_STATUS_CODES = frozenset({404, 429, 500, 503})
RETRYABLE_MODEL_ERRORS: tuple[type[BaseException], ...] = (
    ModelThrottledException,
    genai_errors.APIError,
    TimeoutError,
    ConnectionError,
)


def parse_model_spec(model_spec: str) -> tuple[str, str]:
    if not isinstance(model_spec, str) or not model_spec.strip():
        raise ValueError("model_spec must be a non-empty string.")
    cleaned = model_spec.strip()
    if "/" not in cleaned:
        return DEFAULT_PROVIDER, cleaned
    raw_provider, raw_model_id = cleaned.split("/", 1)
    provider = raw_provider.strip().lower()
    model_id = raw_model_id.strip()
    if not provider or not model_id:
        raise ValueError(f"Invalid model_spec '{model_spec}': expected '<provider>/<model_id>'.")
    return provider, model_id


def build_gemini_model(
    model_spec: str,
    thinking_level: str = "low",
    max_output_tokens: int = 4096,
    api_key: str | None = None,
    *,
    model_cls: type[GeminiModel] | None = None,
) -> GeminiModel:
    provider, model_id = parse_model_spec(model_spec)
    if provider != DEFAULT_PROVIDER:
        raise ValueError(f"Unsupported Gemini provider '{provider}' in '{model_spec}'.")
    level = str(thinking_level or "").strip().lower()
    if level not in VALID_THINKING_LEVELS:
        raise ValueError(f"Invalid thinking_level '{thinking_level}'.")
    if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int) or max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be a positive integer.")

    target_cls = model_cls if model_cls is not None else GeminiModel
    kwargs: dict[str, Any] = {
        "model_id": model_id,
        "params": {
            "max_output_tokens": max_output_tokens,
            "thinking_config": {"thinking_level": level},
        },
    }
    if isinstance(api_key, str) and api_key.strip():
        kwargs["client_args"] = {"api_key": api_key.strip()}
    return target_cls(**kwargs)


def is_retryable_model_error(exc: BaseException) -> bool:
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code is None:
            code = getattr(exc, "status_code", None)
        return code in RETRYABLE_STATUS_CODES
    return isinstance(exc, (ModelThrottledException, TimeoutError, ConnectionError))


__all__ = [
    "DEFAULT_PROVIDER",
    "RETRYABLE_MODEL_ERRORS",
    "RETRYABLE_STATUS_CODES",
    "VALID_THINKING_LEVELS",
    "build_gemini_model",
    "is_retryable_model_error",
    "parse_model_spec",
]
