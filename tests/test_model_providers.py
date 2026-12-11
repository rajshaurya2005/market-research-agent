from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sys
import types
import unittest
import warnings
from typing import Any
from unittest import mock

import botocore.exceptions
import httpx
from google.genai import errors as genai_errors
from strands.models import Model
from strands.models.anthropic import AnthropicModel
from strands.models.bedrock import BedrockModel
from strands.models.gemini import GeminiModel
from strands.models.llamacpp import LlamaCppModel
from strands.types.exceptions import EventLoopException, ModelThrottledException

from market_agent import dispatcher
from market_agent.dispatcher.agent_factory import _build_model_config, build_agent
from market_agent.research import (
    DEFAULT_PROVIDER,
    RETRYABLE_MODEL_ERRORS,
    RETRYABLE_STATUS_CODES,
    SUPPORTED_PROVIDERS,
    build_gemini_model,
    build_model,
    is_retryable_model_error,
    parse_model_spec,
    run_map_reduce,
)
from market_agent.research import map_reduce as map_reduce_mod
from market_agent.schemas.research import ModelSelection, PrefetchBundle

_ENV_KEYS_TO_CLEAR = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GEMINI_BASE_URL",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "LITELLM_API_KEY",
    "LITELLM_BASE_URL",
    "OLLAMA_HOST",
    "OLLAMA_API_KEY",
    "MISTRAL_API_KEY",
    "MISTRAL_BASE_URL",
    "LLAMACPP_BASE_URL",
    "LLAMA_API_KEY",
    "LLAMA_BASE_URL",
    "WRITER_API_KEY",
    "WRITER_BASE_URL",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_ENDPOINT_URL",
    "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
    "AWS_BEARER_TOKEN_BEDROCK",
    "MARKET_AGENT_LLM_API_KEY",
    "MARKET_AGENT_BASE_URL",
    "MARKET_AGENT_TEMPERATURE",
    "MARKET_AGENT_BEDROCK_ENDPOINT",
    "MARKET_AGENT_MODEL",
)


@contextlib.contextmanager
def _clean_env(extra: dict[str, str] | None = None):
    cleaned = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS_TO_CLEAR}
    if extra:
        cleaned.update(extra)
    with mock.patch.dict(os.environ, cleaned, clear=True):
        yield


@contextlib.contextmanager
def _patched_modules(fake_modules: dict[str, types.ModuleType], reload_targets: tuple[str, ...]):
    saved: dict[str, Any] = {}
    for name in (*fake_modules.keys(), *reload_targets):
        saved[name] = sys.modules.get(name)
    try:
        for name in reload_targets:
            sys.modules.pop(name, None)
        for name, mod in fake_modules.items():
            sys.modules[name] = mod
        yield
    finally:
        for name in (*fake_modules.keys(), *reload_targets):
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]


class FakeStrandsModel(Model):
    def __init__(
        self,
        *,
        model_id: str = "fake/test-model",
        text: str = "Synthetic briefing complete.",
        structured_payload: dict[str, Any] | None = None,
        fail_with: BaseException | None = None,
    ) -> None:
        self._config: dict[str, Any] = {"model_id": model_id}
        self._text = text
        self._structured_payload = structured_payload
        self._fail_with = fail_with
        self.calls: int = 0

    def update_config(self, **model_config: Any) -> None:
        self._config.update(model_config)

    def get_config(self) -> dict[str, Any]:
        return dict(self._config)

    async def stream(
        self,
        messages: Any,
        tool_specs: Any = None,
        system_prompt: str | None = None,
        **kwargs: Any,
    ):
        _ = (messages, system_prompt, kwargs)
        self.calls += 1
        if self._fail_with is not None:
            raise self._fail_with
        if tool_specs and self._structured_payload is not None:
            tool_name = tool_specs[0]["name"]
            yield {"messageStart": {"role": "assistant"}}
            yield {"contentBlockStart": {"start": {"toolUse": {"toolUseId": "tu-1", "name": tool_name}}}}
            yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(self._structured_payload)}}}}
            yield {"contentBlockStop": {}}
            yield {"messageStop": {"stopReason": "tool_use"}}
            yield {"metadata": {"usage": {"inputTokens": 12, "outputTokens": 18, "totalTokens": 30}}}
            return
        yield {"messageStart": {"role": "assistant"}}
        yield {"contentBlockStart": {"start": {}}}
        yield {"contentBlockDelta": {"delta": {"text": self._text}}}
        yield {"contentBlockStop": {}}
        yield {"messageStop": {"stopReason": "end_turn"}}
        yield {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 15, "totalTokens": 25}}}

    async def structured_output(self, output_model: Any, prompt: Any, system_prompt: str | None = None, **kwargs: Any):
        _ = (prompt, system_prompt, kwargs)
        yield {"output": output_model.model_validate(self._structured_payload)}


def _make_fake_openai_modules() -> dict[str, types.ModuleType]:
    openai_mod = types.ModuleType("openai")
    openai_types = types.ModuleType("openai.types")
    openai_chat = types.ModuleType("openai.types.chat")
    openai_parsed = types.ModuleType("openai.types.chat.parsed_chat_completion")

    class _ParsedChatCompletion:
        pass

    class _AsyncOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class _APIError(Exception):
        pass

    openai_mod.AsyncOpenAI = _AsyncOpenAI
    openai_mod.APIError = _APIError
    openai_mod.OpenAIError = _APIError
    openai_parsed.ParsedChatCompletion = _ParsedChatCompletion
    return {
        "openai": openai_mod,
        "openai.types": openai_types,
        "openai.types.chat": openai_chat,
        "openai.types.chat.parsed_chat_completion": openai_parsed,
    }


def _make_fake_litellm_modules() -> dict[str, types.ModuleType]:
    litellm_mod = types.ModuleType("litellm")
    litellm_exc = types.ModuleType("litellm.exceptions")
    litellm_utils = types.ModuleType("litellm.utils")

    class _BadRequestError(Exception):
        pass

    class _ContextWindowExceededError(Exception):
        pass

    litellm_mod.provider_list = ["openai", "anthropic", "google", "bedrock"]
    litellm_exc.BadRequestError = _BadRequestError
    litellm_exc.ContextWindowExceededError = _ContextWindowExceededError
    litellm_utils.supports_response_schema = lambda **_kw: True
    return {
        **_make_fake_openai_modules(),
        "litellm": litellm_mod,
        "litellm.exceptions": litellm_exc,
        "litellm.utils": litellm_utils,
    }


def _make_fake_ollama_modules() -> dict[str, types.ModuleType]:
    ollama_mod = types.ModuleType("ollama")
    return {"ollama": ollama_mod}


def _make_fake_mistral_modules() -> dict[str, types.ModuleType]:
    mistral_mod = types.ModuleType("mistralai")
    mistral_client = types.ModuleType("mistralai.client")

    class _Mistral:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    mistral_client.Mistral = _Mistral
    return {"mistralai": mistral_mod, "mistralai.client": mistral_client}


def _make_fake_llamaapi_modules() -> dict[str, types.ModuleType]:
    mod = types.ModuleType("llama_api_client")

    class _LlamaAPIClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    mod.LlamaAPIClient = _LlamaAPIClient
    return {"llama_api_client": mod}


def _make_fake_writer_modules() -> dict[str, types.ModuleType]:
    mod = types.ModuleType("writerai")

    class _AsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    mod.AsyncClient = _AsyncClient
    return {"writerai": mod}


class TestModelErrors(unittest.TestCase):
    def test_retryable_tuple_contains_core_and_installed_sdks(self) -> None:
        self.assertEqual(RETRYABLE_STATUS_CODES, frozenset({404, 429, 500, 502, 503, 504, 529}))
        for exc_cls in (
            ModelThrottledException,
            EventLoopException,
            TimeoutError,
            ConnectionError,
            OSError,
            httpx.HTTPError,
            genai_errors.APIError,
            botocore.exceptions.ClientError,
        ):
            self.assertIn(exc_cls, RETRYABLE_MODEL_ERRORS)

    def test_event_loop_unwrapping_and_depth_limit(self) -> None:
        inner = ModelThrottledException("rate limited")
        wrapped_1 = EventLoopException(inner)
        wrapped_3 = EventLoopException(EventLoopException(EventLoopException(inner)))
        wrapped_4 = EventLoopException(wrapped_3)
        wrapped_5 = EventLoopException(wrapped_4)

        self.assertTrue(is_retryable_model_error(wrapped_1))
        self.assertTrue(is_retryable_model_error(wrapped_3))
        self.assertTrue(is_retryable_model_error(wrapped_4))
        self.assertFalse(is_retryable_model_error(wrapped_5))
        self.assertFalse(is_retryable_model_error(EventLoopException(ValueError("bad input"))))

    def test_httpx_and_aws_client_errors(self) -> None:
        req = httpx.Request("POST", "https://api.example.com/v1/chat")
        for code in (404, 429, 500, 502, 503, 504, 529):
            resp = httpx.Response(code, request=req)
            self.assertTrue(is_retryable_model_error(httpx.HTTPStatusError("err", request=req, response=resp)))
        for code in (400, 401, 403, 422):
            resp = httpx.Response(code, request=req)
            self.assertFalse(is_retryable_model_error(httpx.HTTPStatusError("err", request=req, response=resp)))

        self.assertTrue(is_retryable_model_error(httpx.ReadTimeout("slow", request=req)))
        self.assertTrue(is_retryable_model_error(httpx.ConnectError("down", request=req)))

        throttled_aws = botocore.exceptions.ClientError(
            {"Error": {"Code": "ThrottlingException"}, "ResponseMetadata": {"HTTPStatusCode": 400}},
            "Converse",
        )
        server_aws = botocore.exceptions.ClientError(
            {"Error": {"Code": "Unknown"}, "ResponseMetadata": {"HTTPStatusCode": 503}},
            "Converse",
        )
        denied_aws = botocore.exceptions.ClientError(
            {"Error": {"Code": "AccessDeniedException"}, "ResponseMetadata": {"HTTPStatusCode": 403}},
            "Converse",
        )
        self.assertTrue(is_retryable_model_error(throttled_aws))
        self.assertTrue(is_retryable_model_error(server_aws))
        self.assertFalse(is_retryable_model_error(denied_aws))

    def test_duck_typed_status_and_class_names(self) -> None:
        class _StatusErr(Exception):
            def __init__(self, **attrs: Any) -> None:
                for key, val in attrs.items():
                    setattr(self, key, val)

        self.assertTrue(is_retryable_model_error(_StatusErr(status_code=529)))
        self.assertTrue(is_retryable_model_error(_StatusErr(code=504)))
        self.assertTrue(is_retryable_model_error(_StatusErr(http_status=502)))
        self.assertTrue(is_retryable_model_error(_StatusErr(response=types.SimpleNamespace(status_code=429))))
        for code in (400, 401, 403, 422):
            self.assertFalse(is_retryable_model_error(_StatusErr(status_code=code)))
        self.assertFalse(is_retryable_model_error(_StatusErr(status_code=True)))

        for name in (
            "RateLimitError",
            "APITimeoutError",
            "APIConnectionError",
            "InternalServerError",
            "ServiceUnavailableError",
            "Timeout",
            "ConnectTimeoutError",
            "ReadTimeoutError",
            "EndpointConnectionError",
            "ThrottlingException",
            "OverloadedError",
        ):
            dyn_cls = type(name, (Exception,), {})
            self.assertTrue(is_retryable_model_error(dyn_cls("transient")))

        self.assertFalse(is_retryable_model_error(ValueError("bad")))
        self.assertFalse(is_retryable_model_error(RuntimeError("generic")))


class TestInstalledProviderBuilders(unittest.TestCase):
    def test_parse_aliases_and_supported_providers(self) -> None:
        self.assertEqual(DEFAULT_PROVIDER, "google")
        self.assertEqual(parse_model_spec("gemini/gemini-2.5-flash"), ("google", "gemini-2.5-flash"))
        self.assertEqual(parse_model_spec("openai-chat/gpt-4o"), ("openai_chat", "gpt-4o"))
        self.assertEqual(parse_model_spec("litellm/openai/gpt-4o"), ("litellm", "openai/gpt-4o"))
        for provider in (
            "google",
            "anthropic",
            "openai",
            "openai_chat",
            "bedrock",
            "bedrock-mantle",
            "litellm",
            "ollama",
            "mistral",
            "llamacpp",
            "llamaapi",
            "writer",
        ):
            self.assertIn(provider, SUPPORTED_PROVIDERS)

    def test_google_and_gemini_alias_with_zero_api_keys(self) -> None:
        with _clean_env():
            model = build_model("gemini/gemini-2.5-flash", thinking_level="medium", max_output_tokens=2048)
            self.assertIsInstance(model, GeminiModel)
            self.assertEqual(model.config["model_id"], "gemini-2.5-flash")
            self.assertEqual(
                model.config["params"],
                {"max_output_tokens": 2048, "thinking_config": {"thinking_level": "medium"}},
            )
            self.assertEqual(model.client_args, {})

        with _clean_env(
            {
                "MARKET_AGENT_LLM_API_KEY": "override-key-123",
                "MARKET_AGENT_BASE_URL": "https://proxy.example.com/gemini",
                "MARKET_AGENT_TEMPERATURE": "0.35",
            }
        ):
            model_ov = build_model("google/gemini-3.5-flash-lite", max_output_tokens=1024)
            self.assertEqual(model_ov.client_args["api_key"], "override-key-123")
            self.assertEqual(model_ov.client_args["http_options"], {"base_url": "https://proxy.example.com/gemini"})
            self.assertEqual(model_ov.config["params"]["temperature"], 0.35)
            self.assertNotIn("thinking_config", model_ov.config["params"])

    def test_anthropic_adaptive_extended_and_small_token_cap(self) -> None:
        sample_msgs = [{"role": "user", "content": [{"text": "hi"}]}]
        with _clean_env():
            adaptive = build_model("anthropic/claude-sonnet-4-6", thinking_level="medium", max_output_tokens=4096)
            self.assertIsInstance(adaptive, AnthropicModel)
            self.assertEqual(adaptive.config["model_id"], "claude-sonnet-4-6")
            self.assertEqual(adaptive.config["max_tokens"], 4096)
            self.assertEqual(
                adaptive.config["params"],
                {"thinking": {"type": "adaptive"}, "output_config": {"effort": "medium"}},
            )
            self.assertNotIn("temperature", adaptive.config["params"])
            adaptive.format_request(sample_msgs)

            adaptive_dot = build_model("anthropic/claude-opus-4.6", thinking_level="high", max_output_tokens=8192)
            self.assertEqual(adaptive_dot.config["params"]["output_config"], {"effort": "high"})

            extended = build_model("anthropic/claude-sonnet-4-5", thinking_level="high", max_output_tokens=2048)
            budget = extended.config["params"]["thinking"]["budget_tokens"]
            self.assertEqual(extended.config["params"]["thinking"]["type"], "enabled")
            self.assertGreaterEqual(budget, 1024)
            self.assertLess(budget, 2048)
            extended.format_request(sample_msgs)

            small_cap = build_model("anthropic/claude-sonnet-4-5", thinking_level="low", max_output_tokens=1024)
            self.assertNotIn("params", small_cap.config)
            small_cap.format_request(sample_msgs)

            minimal = build_model("anthropic/claude-sonnet-4-5", thinking_level="minimal", max_output_tokens=4096)
            self.assertNotIn("params", minimal.config)
            minimal.format_request(sample_msgs)

            temp_with_thinking = build_model(
                "anthropic/claude-sonnet-4-6",
                thinking_level="low",
                max_output_tokens=4096,
                temperature=0.2,
            )
            self.assertNotIn("temperature", temp_with_thinking.config["params"])
            temp_with_thinking.format_request(sample_msgs)

            temp_no_thinking = build_model(
                "anthropic/claude-sonnet-4-6",
                thinking_level="minimal",
                max_output_tokens=4096,
                temperature=0.2,
            )
            self.assertEqual(temp_no_thinking.config["params"]["temperature"], 0.2)
            req = temp_no_thinking.format_request(sample_msgs)
            self.assertEqual(req["extra_body"]["temperature"], 0.2)

            claude_47_temp = build_model(
                "anthropic/claude-opus-4-7",
                thinking_level="minimal",
                max_output_tokens=4096,
                temperature=0.2,
            )
            self.assertNotIn("params", claude_47_temp.config)
            claude_47_temp.format_request(sample_msgs)

    def test_bedrock_and_llamacpp_with_zero_api_keys(self) -> None:
        with _clean_env({"AWS_REGION": "us-east-1", "AWS_BEARER_TOKEN_BEDROCK": "bedrock-token-xyz"}):
            bedrock = build_model("bedrock/us.anthropic.claude-sonnet-4-6", max_output_tokens=4096, temperature=0.1)
            self.assertIsInstance(bedrock, BedrockModel)
            self.assertEqual(bedrock.config["model_id"], "us.anthropic.claude-sonnet-4-6")
            self.assertEqual(bedrock.config["max_tokens"], 4096)
            self.assertEqual(bedrock.config["temperature"], 0.1)

        with _clean_env():
            llama_default = build_model("llamacpp/qwen2.5-7b", max_output_tokens=2048)
            self.assertIsInstance(llama_default, LlamaCppModel)
            self.assertEqual(llama_default.base_url, "http://localhost:8080")
            self.assertEqual(llama_default.config["model_id"], "qwen2.5-7b")
            self.assertEqual(llama_default.config["params"], {"max_tokens": 2048})

        with _clean_env({"LLAMACPP_BASE_URL": "http://127.0.0.1:9090"}):
            llama_custom = build_model("llamacpp/default", max_output_tokens=1024)
            self.assertEqual(llama_custom.base_url, "http://127.0.0.1:9090")

    def test_validation_errors(self) -> None:
        with _clean_env():
            with self.assertRaises(ValueError):
                build_model("unknown/model-x")
            with self.assertRaises(ValueError):
                build_model("google/gemini-3.5-flash-lite", thinking_level="extreme")
            with self.assertRaises(ValueError):
                build_model("google/gemini-3.5-flash-lite", max_output_tokens=0)
            with self.assertRaises(ValueError):
                build_model("google/gemini-3.5-flash-lite", max_output_tokens=True)
            with self.assertRaises(ValueError):
                build_model("google/gemini-3.5-flash-lite", temperature=True)
            with self.assertRaises(ValueError):
                build_gemini_model("anthropic/claude-sonnet-4-6")
        with _clean_env({"MARKET_AGENT_TEMPERATURE": "not-a-number"}):
            with self.assertRaises(ValueError):
                build_model("google/gemini-3.5-flash-lite")


class TestMockedOptionalProviderBuilders(unittest.TestCase):
    def test_openai_responses_and_bedrock_mantle(self) -> None:
        with (
            _clean_env({"OPENAI_API_KEY": "sk-test-openai"}),
            _patched_modules(_make_fake_openai_modules(), ("strands.models.openai_responses", "strands.models.openai")),
            mock.patch("importlib.metadata.version", return_value="2.5.0"),
        ):
            model = build_model("openai/gpt-5-mini", thinking_level="high", max_output_tokens=3072)
            self.assertEqual(type(model).__name__, "OpenAIResponsesModel")
            self.assertEqual(model.config["model_id"], "gpt-5-mini")
            self.assertEqual(
                model.config["params"],
                {"max_output_tokens": 3072, "reasoning": {"effort": "high"}},
            )
            self.assertEqual(model.client_args, {"api_key": "sk-test-openai"})

            non_reasoning = build_model("openai/gpt-4o", thinking_level="low", max_output_tokens=2048)
            self.assertEqual(non_reasoning.config["params"], {"max_output_tokens": 2048})

        with (
            _clean_env({"AWS_REGION": "us-west-2"}),
            _patched_modules(_make_fake_openai_modules(), ("strands.models.openai_responses", "strands.models.openai")),
            mock.patch("importlib.metadata.version", return_value="2.5.0"),
        ):
            mantle = build_model("bedrock-mantle/openai.gpt-5.6", thinking_level="medium", max_output_tokens=4096)
            self.assertEqual(type(mantle).__name__, "OpenAIResponsesModel")
            self.assertEqual(mantle._bedrock_mantle_config, {"region": "us-west-2"})
            self.assertEqual(mantle.config["params"]["reasoning"], {"effort": "medium"})
            self.assertEqual(mantle.client_args, {})

    def test_openai_chat_native_and_custom_gateway_base_url(self) -> None:
        with (
            _clean_env({"OPENAI_API_KEY": "sk-native"}),
            _patched_modules(_make_fake_openai_modules(), ("strands.models.openai",)),
        ):
            chat_4o = build_model("openai-chat/gpt-4o", thinking_level="low", max_output_tokens=2048)
            self.assertEqual(type(chat_4o).__name__, "OpenAIModel")
            self.assertEqual(chat_4o.config["params"], {"max_completion_tokens": 2048})
            self.assertEqual(chat_4o.client_args, {"api_key": "sk-native"})

            chat_o3 = build_model("openai-chat/o3-mini", thinking_level="low", max_output_tokens=2048)
            self.assertEqual(
                chat_o3.config["params"],
                {"max_completion_tokens": 2048, "reasoning_effort": "low"},
            )

            chat_56 = build_model("openai-chat/gpt-5.6", thinking_level="medium", max_output_tokens=2048)
            self.assertEqual(chat_56.config["params"], {"max_completion_tokens": 2048})

        with (
            _clean_env(
                {
                    "MARKET_AGENT_LLM_API_KEY": "or-key-123",
                    "MARKET_AGENT_BASE_URL": "https://openrouter.ai/api/v1",
                }
            ),
            _patched_modules(_make_fake_openai_modules(), ("strands.models.openai",)),
        ):
            gateway = build_model("openai_chat/deepseek/deepseek-r1", thinking_level="high", max_output_tokens=2048)
            self.assertEqual(gateway.config["model_id"], "deepseek/deepseek-r1")
            self.assertEqual(gateway.config["params"], {"max_tokens": 2048})
            self.assertEqual(
                gateway.client_args,
                {"api_key": "or-key-123", "base_url": "https://openrouter.ai/api/v1"},
            )

    def test_litellm_ollama_mistral_llamaapi_writer(self) -> None:
        with (
            _clean_env({"LITELLM_API_KEY": "litellm-k", "LITELLM_BASE_URL": "http://localhost:4000"}),
            _patched_modules(_make_fake_litellm_modules(), ("strands.models.litellm", "strands.models.openai")),
        ):
            lite = build_model("litellm/openai/gpt-4o", max_output_tokens=2048)
            self.assertEqual(type(lite).__name__, "LiteLLMModel")
            self.assertEqual(lite.config["model_id"], "openai/gpt-4o")
            self.assertEqual(lite.config["params"], {"max_tokens": 2048})
            self.assertEqual(lite.client_args, {"api_key": "litellm-k", "api_base": "http://localhost:4000"})

        with (
            _clean_env({"OLLAMA_HOST": "http://127.0.0.1:11434", "OLLAMA_API_KEY": "oll-tok"}),
            _patched_modules(_make_fake_ollama_modules(), ("strands.models.ollama",)),
        ):
            oll = build_model("ollama/llama3.2", max_output_tokens=1024)
            self.assertEqual(type(oll).__name__, "OllamaModel")
            self.assertEqual(oll.host, "http://127.0.0.1:11434")
            self.assertEqual(oll.config["max_tokens"], 1024)
            self.assertEqual(oll.client_args, {"headers": {"Authorization": "Bearer oll-tok"}})

        with (
            _clean_env({"MISTRAL_API_KEY": "mis-key", "MISTRAL_BASE_URL": "https://api.mistral.example"}),
            _patched_modules(_make_fake_mistral_modules(), ("strands.models.mistral",)),
        ):
            mis = build_model("mistral/mistral-large-latest", max_output_tokens=2048)
            self.assertEqual(type(mis).__name__, "MistralModel")
            self.assertEqual(mis.config["max_tokens"], 2048)
            self.assertEqual(mis.client_args, {"server_url": "https://api.mistral.example", "api_key": "mis-key"})

        with (
            _clean_env({"LLAMA_API_KEY": "llama-k"}),
            _patched_modules(_make_fake_llamaapi_modules(), ("strands.models.llamaapi",)),
            warnings.catch_warnings(),
        ):
            warnings.simplefilter("ignore", DeprecationWarning)
            llama_api = build_model("llamaapi/Llama-4-Maverick", max_output_tokens=1024)
            self.assertEqual(type(llama_api).__name__, "LlamaAPIModel")
            self.assertEqual(llama_api.config["max_completion_tokens"], 1024)

        with (
            _clean_env({"WRITER_API_KEY": "writer-k"}),
            _patched_modules(_make_fake_writer_modules(), ("strands.models.writer",)),
        ):
            writer = build_model("writer/palmyra-x5", max_output_tokens=1024)
            self.assertEqual(type(writer).__name__, "WriterModel")
            self.assertEqual(writer.config["max_tokens"], 1024)

    def test_missing_optional_sdk_raises_actionable_import_error(self) -> None:
        with _clean_env():
            with self.assertRaises(ImportError) as ctx_openai:
                build_model("openai/gpt-5-mini")
            self.assertIn("uv sync --extra openai", str(ctx_openai.exception))

            with self.assertRaises(ImportError) as ctx_ollama:
                build_model("ollama/llama3.2")
            self.assertIn("uv sync --extra ollama", str(ctx_ollama.exception))

            with self.assertRaises(ImportError) as ctx_llamaapi:
                build_model("llamaapi/Llama-4-Maverick")
            self.assertIn('uv add "strands-agents[llamaapi]>=1.69.0"', str(ctx_llamaapi.exception))

            with self.assertRaises(ImportError) as ctx_writer:
                build_model("writer/palmyra-x5")
            self.assertIn('uv add "strands-agents[writer]>=1.69.0"', str(ctx_writer.exception))


class TestFakeStrandsModelEndToEnd(unittest.TestCase):
    def test_real_build_agent_with_fake_model_and_anthropic_zero_keys(self) -> None:
        fake_model = FakeStrandsModel(text="Provider-agnostic harness works.")
        with _clean_env():
            model_arg, effort_arg = _build_model_config(fake_model, thinking_level="high", max_output_tokens=2048)
            self.assertIs(model_arg, fake_model)
            self.assertEqual(effort_arg, "auto")

            agent = build_agent(
                model_spec=fake_model,
                tools_override=["read_profile"],
                instructions_override="Return a concise status.",
            )
            with contextlib.redirect_stdout(io.StringIO()):
                result = agent("Status check?")
            self.assertIn("Provider-agnostic harness works.", str(result))
            self.assertEqual(fake_model.calls, 1)

            anthropic_agent = build_agent(
                model_spec="anthropic/claude-sonnet-4-6",
                tools_override=["read_profile"],
                thinking_level="medium",
                max_output_tokens=4096,
            )
            self.assertIsInstance(anthropic_agent.model, AnthropicModel)
            self.assertEqual(set(anthropic_agent.tool_names), {"read_profile"})

    def test_real_map_reduce_with_fake_model_and_event_loop_step_down(self) -> None:
        bundle = PrefetchBundle(
            crypto={"bitcoin": {"usd": 95000.0, "usd_24h_change": 3.2}},
            news_items=[
                {
                    "coin": "bitcoin",
                    "title": "Bitcoin rallies",
                    "url": "https://example.com/btc",
                }
            ],
        )
        valid_payload = {
            "bucket": "crypto",
            "summary": "BTC rose 3.2% to $95,000.",
            "key_moves": ["BTC +3.2%"],
            "catalysts": ["ETF inflows"],
            "risks": ["Volatility"],
            "cited_urls": ["https://example.com/btc", "https://hallucinated.example.com/fake"],
            "grounded": True,
        }
        primary = FakeStrandsModel(
            model_id="anthropic/claude-sonnet-4-6",
            fail_with=EventLoopException(ModelThrottledException("429 throttled")),
        )
        fallback = FakeStrandsModel(
            model_id="google/gemini-3.5-flash-lite",
            structured_payload=valid_payload,
        )
        built_specs: list[str] = []

        def _fake_build_model(model_spec: str, **_kwargs: Any) -> Model:
            built_specs.append(model_spec)
            return primary if model_spec == "anthropic/claude-sonnet-4-6" else fallback

        worker_models = {
            "crypto": ModelSelection(
                tier="standard",
                model_spec="anthropic/claude-sonnet-4-6",
                thinking_level="low",
                max_output_tokens=1024,
                fallback_chain=("google/gemini-3.5-flash-lite",),
                reason="worker_primary",
            )
        }
        with mock.patch.object(map_reduce_mod, "build_model", side_effect=_fake_build_model):
            result = run_map_reduce(bundle, {}, worker_models)

        self.assertEqual(built_specs, ["anthropic/claude-sonnet-4-6", "google/gemini-3.5-flash-lite"])
        self.assertEqual(primary.calls, 1)
        self.assertEqual(fallback.calls, 1)
        self.assertEqual(result.failed_buckets, [])
        self.assertEqual(result.worker_tokens, 30)
        self.assertEqual(len(result.digests), 1)
        self.assertEqual(result.digests[0].cited_urls, ["https://example.com/btc"])
        self.assertFalse(result.digests[0].grounded)

    def test_dispatcher_build_model_patch_seam(self) -> None:
        fake_agent = mock.MagicMock()
        fake_agent.tool_names = ["read_profile"]
        fake_model = FakeStrandsModel(model_id="custom/mocked")

        with (
            mock.patch.object(dispatcher, "build_model", return_value=fake_model) as mock_builder,
            mock.patch.object(dispatcher, "create_harness", return_value=fake_agent) as mock_create,
        ):
            build_agent(
                model_spec="openai/gpt-5-mini",
                thinking_level="high",
                max_output_tokens=2048,
                tools_override=["read_profile"],
            )

        mock_builder.assert_called_once_with(
            "openai/gpt-5-mini",
            thinking_level="high",
            max_output_tokens=2048,
        )
        self.assertIs(mock_create.call_args.kwargs["model"], fake_model)
        self.assertEqual(mock_create.call_args.kwargs["effort"], "auto")


if __name__ == "__main__":
    unittest.main()
