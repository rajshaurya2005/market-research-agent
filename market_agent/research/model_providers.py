from __future__ import annotations

import importlib
import os
import re
from dataclasses import dataclass
from typing import Any, Callable

from strands.models import Model

PROVIDER_ALIASES: dict[str, str] = {"gemini": "google", "openai-chat": "openai_chat"}
SUPPORTED_PROVIDERS: frozenset[str] = frozenset(
    {
        "google", "anthropic", "openai", "openai_chat", "bedrock", "bedrock-mantle",
        "litellm", "ollama", "mistral", "llamacpp", "llamaapi", "writer",
    }
)
_PROJECT_EXTRAS: frozenset[str] = frozenset({"anthropic", "openai", "litellm", "ollama", "mistral"})

_ANTHROPIC_VERSION_RE = re.compile(r"(?:^|[-_.])([4-9])[-.]([0-9]{1,2})(?!\d)")
_OPENAI_REASONING_RE = re.compile(r"^(?:o[134](?:[-.]|$)|gpt-5(?:[-.]|$)|gpt-6(?:[-.]|$)|codex(?:[-.]|$))", re.IGNORECASE)
_ANTHROPIC_THINKING_BUDGETS: dict[str, int] = {"low": 1024, "medium": 4096, "high": 8192}
_ANTHROPIC_LEGACY_VERSION = "2023-06-01"
_ANTHROPIC_DEFAULT_MAX_TOKENS = 4096
_OLLAMA_DEFAULT_HOST = "http://127.0.0.1:11434"
_LLAMACPP_DEFAULT_URL = "http://localhost:8080"


@dataclass(frozen=True)
class ProviderBuildOptions:
    thinking_level: str | None = None
    max_output_tokens: int | None = None
    api_key: str | None = None
    temperature: float | None = None
    model_cls: type[Any] | None = None


def normalize_provider(provider: str) -> str:
    cleaned = provider.strip().lower()
    return PROVIDER_ALIASES.get(cleaned, cleaned)


def _env(name: str) -> str | None:
    return (os.getenv(name) or "").strip() or None


def _resolve_api_key(explicit: str | None, *native_vars: str) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if override := _env("MARKET_AGENT_LLM_API_KEY"):
        return override
    return next((val for var in native_vars if (val := _env(var))), None)


def _resolve_base_url(*native_vars: str) -> str | None:
    if override := _env("MARKET_AGENT_BASE_URL"):
        return override
    return next((val for var in native_vars if (val := _env(var))), None)


def resolve_temperature(temperature: float | None) -> float | None:
    if temperature is not None:
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)):
            raise ValueError("temperature must be a numeric float.")
        return float(temperature)
    if (raw := _env("MARKET_AGENT_TEMPERATURE")) is None:
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid MARKET_AGENT_TEMPERATURE '{raw}': expected a float.") from exc


def _import_model_cls(module_path: str, class_name: str, extra_name: str, model_cls: type[Any] | None = None) -> type[Any]:
    if model_cls is not None:
        return model_cls
    try:
        module = importlib.import_module(module_path)
    except ImportError as exc:
        hint = (
            f"uv sync --extra {extra_name}"
            if extra_name in _PROJECT_EXTRAS
            else f'uv add "strands-agents[{extra_name}]>=1.69.0"'
        )
        raise ImportError(f"Provider '{class_name}' requires optional dependencies. Install with: {hint}") from exc
    return getattr(module, class_name)


def _compact(data: dict[str, Any]) -> dict[str, Any]:
    return {key: val for key, val in data.items() if val is not None}


def _model_kwargs(
    model_id: str,
    params: dict[str, Any] | None = None,
    client_args: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"model_id": model_id, **_compact(extra)}
    if params:
        kwargs["params"] = params
    if client_args:
        kwargs["client_args"] = client_args
    return kwargs


def _claude_version(model_id: str) -> tuple[int, int] | None:
    match = _ANTHROPIC_VERSION_RE.search(model_id)
    return (int(match.group(1)), int(match.group(2))) if match is not None else None


def _is_openai_reasoning_model(model_id: str) -> bool:
    cleaned = model_id.strip().lower().rsplit("/", 1)[-1]
    return bool(_OPENAI_REASONING_RE.match(cleaned)) and "chat" not in cleaned


def _supports_openai_chat_reasoning(model_id: str) -> bool:
    cleaned = model_id.strip().lower().rsplit("/", 1)[-1]
    return _is_openai_reasoning_model(cleaned) and not cleaned.startswith("gpt-5.6")


def _anthropic_thinking_params(model_id: str, level: str | None, max_tokens: int) -> dict[str, Any]:
    if level is None or level == "minimal" or max_tokens <= 1024:
        return {}
    ver = _claude_version(model_id)
    if ver is not None and ver >= (4, 6):
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": level}}
    raw_budget = _ANTHROPIC_THINKING_BUDGETS.get(level, 1024)
    return {"thinking": {"type": "enabled", "budget_tokens": max(1024, min(raw_budget, max_tokens - 1))}}


def _build_google(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.gemini", "GeminiModel", "gemini", opts.model_cls)
    params = _compact({
        "max_output_tokens": opts.max_output_tokens,
        "thinking_config": {"thinking_level": opts.thinking_level} if opts.thinking_level else None,
        "temperature": opts.temperature,
    })
    base_url = _resolve_base_url("GOOGLE_GEMINI_BASE_URL")
    client_args = _compact({
        "api_key": _resolve_api_key(opts.api_key),
        "http_options": {"base_url": base_url} if base_url else None,
    })
    return cls(**_model_kwargs(model_id, params, client_args))


def _build_anthropic(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.anthropic", "AnthropicModel", "anthropic", opts.model_cls)
    max_tokens = opts.max_output_tokens or _ANTHROPIC_DEFAULT_MAX_TOKENS
    params = _anthropic_thinking_params(model_id, opts.thinking_level, max_tokens)
    ver = _claude_version(model_id)
    allow_temp = opts.temperature is not None and "thinking" not in params and (ver is None or ver < (4, 7))
    if allow_temp:
        params["temperature"] = opts.temperature
    client_args = _compact({
        "api_key": _resolve_api_key(opts.api_key, "ANTHROPIC_API_KEY"),
        "base_url": _resolve_base_url("ANTHROPIC_BASE_URL"),
        "default_headers": {"anthropic-version": _ANTHROPIC_LEGACY_VERSION} if allow_temp else None,
    })
    return cls(**_model_kwargs(model_id, params, client_args, max_tokens=max_tokens))


def _build_openai(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.openai_responses", "OpenAIResponsesModel", "openai", opts.model_cls)
    use_reasoning = bool(opts.thinking_level) and _is_openai_reasoning_model(model_id)
    params = _compact({
        "max_output_tokens": opts.max_output_tokens,
        "reasoning": {"effort": opts.thinking_level} if use_reasoning else None,
        "temperature": opts.temperature,
    })
    client_args = _compact({
        "api_key": _resolve_api_key(opts.api_key, "OPENAI_API_KEY"),
        "base_url": _resolve_base_url("OPENAI_BASE_URL"),
    })
    return cls(**_model_kwargs(model_id, params, client_args))


def _build_openai_chat(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.openai", "OpenAIModel", "openai", opts.model_cls)
    base_url = _resolve_base_url("OPENAI_BASE_URL")
    token_key = "max_tokens" if base_url else "max_completion_tokens"
    use_reasoning = bool(opts.thinking_level) and not base_url and _supports_openai_chat_reasoning(model_id)
    params = _compact({
        token_key: opts.max_output_tokens,
        "reasoning_effort": opts.thinking_level if use_reasoning else None,
        "temperature": opts.temperature,
    })
    client_args = _compact({"api_key": _resolve_api_key(opts.api_key, "OPENAI_API_KEY"), "base_url": base_url})
    return cls(**_model_kwargs(model_id, params, client_args))


def _build_bedrock(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.bedrock", "BedrockModel", "bedrock", opts.model_cls)
    return cls(**_compact({
        "model_id": model_id, "max_tokens": opts.max_output_tokens,
        "region_name": _env("AWS_REGION") or _env("AWS_DEFAULT_REGION"),
        "endpoint_url": _resolve_base_url("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "AWS_ENDPOINT_URL"),
        "api_key": _resolve_api_key(opts.api_key, "AWS_BEARER_TOKEN_BEDROCK"),
        "temperature": opts.temperature,
    }))


def _build_bedrock_mantle(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.openai_responses", "OpenAIResponsesModel", "openai", opts.model_cls)
    mantle_cfg = _compact({
        "region": _env("AWS_REGION") or _env("AWS_DEFAULT_REGION"),
        "endpoint": _env("MARKET_AGENT_BEDROCK_ENDPOINT"),
    })
    params = _compact({
        "max_output_tokens": opts.max_output_tokens,
        "reasoning": {"effort": opts.thinking_level} if opts.thinking_level else None,
        "temperature": opts.temperature,
    })
    return cls(**_model_kwargs(model_id, params, bedrock_mantle_config=mantle_cfg))


def _build_litellm(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.litellm", "LiteLLMModel", "litellm", opts.model_cls)
    params = _compact({"max_tokens": opts.max_output_tokens, "temperature": opts.temperature})
    client_args = _compact({
        "api_key": _resolve_api_key(opts.api_key, "LITELLM_API_KEY"),
        "api_base": _resolve_base_url("LITELLM_BASE_URL"),
    })
    return cls(**_model_kwargs(model_id, params, client_args))


def _build_ollama(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.ollama", "OllamaModel", "ollama", opts.model_cls)
    host = _resolve_base_url("OLLAMA_HOST") or _OLLAMA_DEFAULT_HOST
    api_key = _resolve_api_key(opts.api_key, "OLLAMA_API_KEY")
    client_args = {"headers": {"Authorization": f"Bearer {api_key}"}} if api_key else None
    return cls(
        host=host, ollama_client_args=client_args,
        **_compact({"model_id": model_id, "max_tokens": opts.max_output_tokens, "temperature": opts.temperature}),
    )


def _build_mistral(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.mistral", "MistralModel", "mistral", opts.model_cls)
    server_url = _resolve_base_url("MISTRAL_BASE_URL")
    return cls(
        api_key=_resolve_api_key(opts.api_key, "MISTRAL_API_KEY"),
        client_args={"server_url": server_url} if server_url else None,
        **_compact({"model_id": model_id, "max_tokens": opts.max_output_tokens, "temperature": opts.temperature}),
    )


def _build_llamacpp(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.llamacpp", "LlamaCppModel", "llamacpp", opts.model_cls)
    params = _compact({"max_tokens": opts.max_output_tokens, "temperature": opts.temperature})
    return cls(**_model_kwargs(model_id, params, base_url=_resolve_base_url("LLAMACPP_BASE_URL") or _LLAMACPP_DEFAULT_URL))


def _build_llamaapi(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.llamaapi", "LlamaAPIModel", "llamaapi", opts.model_cls)
    client_args = _compact({"api_key": _resolve_api_key(opts.api_key, "LLAMA_API_KEY"), "base_url": _resolve_base_url("LLAMA_BASE_URL")})
    return cls(
        client_args=client_args or None,
        **_compact({"model_id": model_id, "max_completion_tokens": opts.max_output_tokens, "temperature": opts.temperature}),
    )


def _build_writer(model_id: str, opts: ProviderBuildOptions) -> Model:
    cls = _import_model_cls("strands.models.writer", "WriterModel", "writer", opts.model_cls)
    client_args = _compact({"api_key": _resolve_api_key(opts.api_key, "WRITER_API_KEY"), "base_url": _resolve_base_url("WRITER_BASE_URL")})
    return cls(
        client_args=client_args or None,
        **_compact({"model_id": model_id, "max_tokens": opts.max_output_tokens, "temperature": opts.temperature}),
    )


PROVIDER_BUILDERS: dict[str, Callable[[str, ProviderBuildOptions], Model]] = {
    "google": _build_google, "anthropic": _build_anthropic, "openai": _build_openai,
    "openai_chat": _build_openai_chat, "bedrock": _build_bedrock, "bedrock-mantle": _build_bedrock_mantle,
    "litellm": _build_litellm, "ollama": _build_ollama, "mistral": _build_mistral,
    "llamacpp": _build_llamacpp, "llamaapi": _build_llamaapi, "writer": _build_writer,
}

__all__ = [
    "PROVIDER_ALIASES", "PROVIDER_BUILDERS", "SUPPORTED_PROVIDERS",
    "ProviderBuildOptions", "normalize_provider", "resolve_temperature",
]
