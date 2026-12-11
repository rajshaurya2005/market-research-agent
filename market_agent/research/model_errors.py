from __future__ import annotations

import importlib
from typing import Any

import httpx
from strands.types.exceptions import EventLoopException, ModelThrottledException

RETRYABLE_STATUS_CODES = frozenset({404, 429, 500, 502, 503, 504, 529})
_MAX_UNWRAP_DEPTH = 4

_RETRYABLE_EXCEPTION_NAMES = frozenset(
    {
        "RateLimitError", "APITimeoutError", "APIConnectionError",
        "InternalServerError", "ServiceUnavailableError", "Timeout",
        "ConnectTimeoutError", "ReadTimeoutError", "EndpointConnectionError",
        "ThrottlingException", "OverloadedError",
    }
)

_RETRYABLE_AWS_CODES = frozenset(
    {
        "ThrottlingException", "Throttling", "TooManyRequestsException",
        "ServiceUnavailableException", "InternalServerException",
        "ModelTimeoutException", "ModelNotReadyException",
        "RequestTimeout", "RequestTimeoutException",
    }
)

_OPTIONAL_ERROR_SPECS: tuple[tuple[str, str], ...] = (
    ("google.genai.errors", "APIError"),
    ("anthropic", "APIError"),
    ("openai", "APIError"),
    ("openai", "OpenAIError"),
    ("litellm.exceptions", "APIError"),
    ("litellm.exceptions", "RateLimitError"),
    ("litellm.exceptions", "Timeout"),
    ("litellm.exceptions", "ServiceUnavailableError"),
    ("litellm.exceptions", "APIConnectionError"),
    ("ollama", "ResponseError"),
    ("ollama", "RequestError"),
    ("mistralai.models", "SDKError"),
    ("mistralai.errors", "MistralError"),
    ("botocore.exceptions", "ClientError"),
    ("botocore.exceptions", "BotoCoreError"),
    ("llama_api_client", "APIError"),
    ("writerai", "APIError"),
)


def _collect_optional_errors() -> tuple[type[BaseException], ...]:
    collected: list[type[BaseException]] = []
    seen: set[type[BaseException]] = set()
    for module_name, attr_name in _OPTIONAL_ERROR_SPECS:
        try:
            candidate = getattr(importlib.import_module(module_name), attr_name)
        except (ImportError, AttributeError):
            continue
        if isinstance(candidate, type) and issubclass(candidate, BaseException) and candidate not in seen:
            seen.add(candidate)
            collected.append(candidate)
    return tuple(collected)


def _build_retryable_error_tuple() -> tuple[type[BaseException], ...]:
    base: tuple[type[BaseException], ...] = (
        ModelThrottledException, EventLoopException, TimeoutError, ConnectionError, OSError, httpx.HTTPError,
    )
    return (*base, *(cls for cls in _collect_optional_errors() if cls not in base))


RETRYABLE_MODEL_ERRORS: tuple[type[BaseException], ...] = _build_retryable_error_tuple()


def _unwrap_exception(exc: BaseException) -> BaseException:
    current = exc
    for _ in range(_MAX_UNWRAP_DEPTH):
        if not isinstance(current, EventLoopException):
            break
        original = getattr(current, "original_exception", None)
        if not isinstance(original, BaseException):
            break
        current = original
    return current


def _coerce_int_status(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _aws_error_retryable(exc: BaseException) -> bool | None:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return None
    err = response.get("Error")
    if isinstance(err, dict) and err.get("Code") in _RETRYABLE_AWS_CODES:
        return True
    meta = response.get("ResponseMetadata")
    if isinstance(meta, dict):
        http_code = _coerce_int_status(meta.get("HTTPStatusCode"))
        if http_code is not None:
            return http_code in RETRYABLE_STATUS_CODES
    return None


def _extract_status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "http_status"):
        if (code := _coerce_int_status(getattr(exc, attr, None))) is not None:
            return code
    return _coerce_int_status(getattr(getattr(exc, "response", None), "status_code", None))


def is_retryable_model_error(exc: BaseException) -> bool:
    target = _unwrap_exception(exc)
    if isinstance(
        target,
        (ModelThrottledException, TimeoutError, ConnectionError, httpx.TimeoutException, httpx.NetworkError),
    ):
        return True
    if isinstance(target, httpx.HTTPStatusError):
        return target.response.status_code in RETRYABLE_STATUS_CODES
    if (aws_flag := _aws_error_retryable(target)) is not None:
        return aws_flag
    if (status := _extract_status_code(target)) is not None:
        return status in RETRYABLE_STATUS_CODES
    return type(target).__name__ in _RETRYABLE_EXCEPTION_NAMES


__all__ = ["RETRYABLE_MODEL_ERRORS", "RETRYABLE_STATUS_CODES", "is_retryable_model_error"]
