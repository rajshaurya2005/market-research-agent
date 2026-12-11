from __future__ import annotations

import asyncio
import os
import types
import unittest
from typing import Any
from unittest import mock

from google.genai import errors as genai_errors
from strands import Agent, ModelRetryStrategy
from strands.agent.conversation_manager import NullConversationManager
from strands.models.anthropic import AnthropicModel
from strands.models.gemini import GeminiModel
from strands.types.exceptions import ModelThrottledException

from market_agent import dispatcher
from market_agent.dispatcher.agent_factory import _build_model_config, build_agent
from market_agent.guards.evidence import evidence_scope, record_evidence
from market_agent.research.map_reduce import (
    BUCKET_SLICE_MAX_CHARS,
    FALLBACK_SLICE_MAX_CHARS,
    MAX_BUCKETS,
    WORKER_MAX_TURNS,
    WORKER_STRUCTURED_OUTPUT_ATTEMPTS,
    WORKER_TOTAL_TOKENS,
    _default_worker_builder,
    compute_synth_token_budget,
    extract_bundle_urls,
    format_map_reduce_brief,
    ground_digest_urls,
    partition_bundle_into_buckets,
    run_map_reduce,
)
from market_agent.research.model_factory import (
    RETRYABLE_MODEL_ERRORS,
    build_gemini_model,
    is_retryable_model_error,
    parse_model_spec,
)
from market_agent.schemas.research import (
    MapReduceResult,
    ModelSelection,
    PrefetchBundle,
    SpecialistDigest,
)
from market_agent.tools import ALL_AGENT_TOOLS


def _fake_result(digest: Any, total_tokens: int) -> types.SimpleNamespace:
    ctx = types.SimpleNamespace(usage={"totalTokens": total_tokens})
    return types.SimpleNamespace(structured_output=digest, invocation_context=ctx)


def _sample_selection(
    model_spec: str = "google/gemini-3.5-flash",
    thinking_level: str = "medium",
    max_output_tokens: int = 1024,
    fallback_chain: tuple[str, ...] = ("google/gemini-3.5-flash-lite",),
) -> ModelSelection:
    return ModelSelection(
        tier="standard",
        model_spec=model_spec,
        thinking_level=thinking_level,
        max_output_tokens=max_output_tokens,
        fallback_chain=fallback_chain,
        reason="test",
    )


class TestModelFactory(unittest.TestCase):
    def test_parse_model_spec_variants_and_errors(self) -> None:
        self.assertEqual(parse_model_spec("google/gemini-3.5-flash-lite"), ("google", "gemini-3.5-flash-lite"))
        self.assertEqual(parse_model_spec("gemini-2.5-flash"), ("google", "gemini-2.5-flash"))
        self.assertEqual(parse_model_spec("OpenAI/gpt-5-mini"), ("openai", "gpt-5-mini"))
        for bad in ("", "   ", "google/", "/gemini-3.5-flash-lite"):
            with self.assertRaises(ValueError):
                parse_model_spec(bad)

    def test_build_gemini_model_params_and_validation(self) -> None:
        model = build_gemini_model(
            "google/gemini-2.5-flash",
            thinking_level="medium",
            max_output_tokens=2048,
            api_key="test-key-123",
        )
        self.assertIsInstance(model, GeminiModel)
        self.assertEqual(model.config["model_id"], "gemini-2.5-flash")
        self.assertEqual(model.config["params"]["max_output_tokens"], 2048)
        self.assertEqual(model.config["params"]["thinking_config"], {"thinking_level": "medium"})
        self.assertEqual(model.client_args, {"api_key": "test-key-123"})

        model_no_key = build_gemini_model("gemini-3.5-flash-lite")
        self.assertEqual(model_no_key.config["model_id"], "gemini-3.5-flash-lite")
        self.assertEqual(model_no_key.client_args, {})

        with self.assertRaises(ValueError):
            build_gemini_model("openai/gpt-5-mini")
        with self.assertRaises(ValueError):
            build_gemini_model("google/gemini-3.5-flash-lite", thinking_level="extreme")
        with self.assertRaises(ValueError):
            build_gemini_model("google/gemini-3.5-flash-lite", max_output_tokens=0)
        with self.assertRaises(ValueError):
            build_gemini_model("google/gemini-3.5-flash-lite", max_output_tokens=True)

    def test_is_retryable_model_error(self) -> None:
        self.assertIn(ModelThrottledException, RETRYABLE_MODEL_ERRORS)
        self.assertIn(genai_errors.APIError, RETRYABLE_MODEL_ERRORS)
        self.assertTrue(is_retryable_model_error(ModelThrottledException("throttled")))
        self.assertTrue(is_retryable_model_error(TimeoutError("timeout")))
        self.assertTrue(is_retryable_model_error(ConnectionError("reset")))
        for code in (404, 429, 500, 503):
            self.assertTrue(is_retryable_model_error(genai_errors.APIError(code, {"error": {"message": "retry"}})))
        for code in (400, 401, 403):
            self.assertFalse(is_retryable_model_error(genai_errors.APIError(code, {"error": {"message": "bad"}})))
        self.assertFalse(is_retryable_model_error(ValueError("not retryable")))


class TestPartitionAndGrounding(unittest.TestCase):
    def test_partition_bundle_into_buckets_caps_and_skips_empty(self) -> None:
        full_bundle = PrefetchBundle(
            prices={"NVDA": {"price": 140.5, "change_1d_pct": 2.4}},
            crypto={"bitcoin": {"usd": 92000.0, "usd_24h_change": 1.8}},
            news_items=[
                {"ticker": "NVDA", "title": "NVDA ships new GPUs", "link": "https://news.example.com/nvda"},
                {"category": "catalyst", "title": "FOMC decision", "url": "https://macro.example.com/fomc"},
            ],
            rss_items=[{"source": "Reuters", "title": "CPI eases", "link": "https://reuters.example.com/cpi"}],
        )
        buckets = partition_bundle_into_buckets(full_bundle, {"question": "What moved NVDA?"})
        self.assertLessEqual(len(buckets), MAX_BUCKETS)
        self.assertEqual(
            list(buckets.keys()),
            ["equities_metals", "crypto", "macro_topics", "catalysts_synthesis"],
        )
        self.assertIn("NVDA", buckets["equities_metals"])
        self.assertIn("bitcoin", buckets["crypto"])
        self.assertIn("CPI eases", buckets["macro_topics"])
        self.assertIn("What moved NVDA?", buckets["catalysts_synthesis"])

        crypto_only = PrefetchBundle(crypto={"ethereum": {"usd": 3100.0}})
        self.assertEqual(list(partition_bundle_into_buckets(crypto_only, {}).keys()), ["crypto"])

        self.assertEqual(partition_bundle_into_buckets(PrefetchBundle(), {}), {})

        long_bundle = PrefetchBundle(compact_text="x" * (BUCKET_SLICE_MAX_CHARS + 500))
        long_buckets = partition_bundle_into_buckets(long_bundle, {})
        self.assertEqual(list(long_buckets.keys()), ["catalysts_synthesis"])
        self.assertEqual(len(long_buckets["catalysts_synthesis"]), BUCKET_SLICE_MAX_CHARS)

        compact_with_scope = partition_bundle_into_buckets(
            PrefetchBundle(compact_text="Bond yields spiked 12bps."),
            {"question": "Why did yields move?"},
        )
        self.assertEqual(list(compact_with_scope.keys()), ["catalysts_synthesis"])
        self.assertIn("Bond yields spiked 12bps.", compact_with_scope["catalysts_synthesis"])
        self.assertIn("Scope question: Why did yields move?", compact_with_scope["catalysts_synthesis"])

    def test_extract_bundle_urls_and_ground_digest_urls(self) -> None:
        bundle = PrefetchBundle(
            news_items=[{"ticker": "AAPL", "title": "AAPL news", "link": "https://Example.COM/aapl"}],
            rss_items=[{"title": "Macro", "url": "https://fed.example.org/rate"}],
            compact_text="See also https://notes.example.net/brief, https://[invalid, https://:80/hostless.",
        )
        urls = extract_bundle_urls(bundle)
        self.assertEqual(
            urls,
            {
                "https://example.com/aapl",
                "https://fed.example.org/rate",
                "https://notes.example.net/brief",
            },
        )

        grounded_digest = SpecialistDigest(
            bucket="equities_metals",
            summary="AAPL moved higher.",
            cited_urls=["https://example.com/aapl"],
        )
        checked_ok = ground_digest_urls(
            grounded_digest,
            urls | {"https://[invalid", "https://:80/hostless", "https://example.com:99999/badport"},
        )
        self.assertTrue(checked_ok.grounded)
        self.assertEqual(checked_ok.cited_urls, ["https://example.com/aapl"])

        mixed_digest = SpecialistDigest(
            bucket="equities_metals",
            summary="AAPL moved higher.",
            cited_urls=["https://example.com/aapl", "https://hallucinated.example.com/fake"],
        )
        checked_stripped = ground_digest_urls(mixed_digest, urls)
        self.assertFalse(checked_stripped.grounded)
        self.assertEqual(checked_stripped.cited_urls, ["https://example.com/aapl"])

        with evidence_scope():
            record_evidence("web_search", {"results": [{"url": "https://live.example.com/sec"}]})
            ev_digest = SpecialistDigest(
                bucket="macro_topics",
                summary="SEC filing",
                cited_urls=["https://live.example.com/sec"],
            )
            checked_ev = ground_digest_urls(ev_digest, set())
            self.assertTrue(checked_ev.grounded)
            self.assertEqual(checked_ev.cited_urls, ["https://live.example.com/sec"])

    def test_compute_synth_token_budget(self) -> None:
        self.assertEqual(compute_synth_token_budget(10000), 38000)
        self.assertEqual(compute_synth_token_budget(40000), 12000)
        self.assertEqual(compute_synth_token_budget(99999, total_cap=48000, floor=12000), 12000)
        self.assertEqual(compute_synth_token_budget(-500), 48000)


class TestRunMapReduce(unittest.TestCase):
    def test_default_worker_builder_constructs_raw_zero_tool_agent(self) -> None:
        sel = _sample_selection(model_spec="google/gemini-3.5-flash-lite", thinking_level="low", max_output_tokens=1536)
        worker = _default_worker_builder("crypto", sel)
        self.assertIsInstance(worker, Agent)
        self.assertEqual(worker.tool_names, [])
        self.assertIsInstance(worker.model, GeminiModel)
        self.assertEqual(worker.model.config["model_id"], "gemini-3.5-flash-lite")
        self.assertEqual(worker.model.config["params"]["max_output_tokens"], 1536)
        self.assertIsInstance(worker.conversation_manager, NullConversationManager)
        self.assertIsInstance(worker._retry_strategy, ModelRetryStrategy)
        self.assertEqual(worker._retry_strategy._max_attempts, 2)
        self.assertEqual(worker._retry_strategy._initial_delay, 1)
        self.assertEqual(worker._retry_strategy._max_delay, 4)

    def test_parallel_execution_limits_tokens_and_grounding(self) -> None:
        bundle = PrefetchBundle(
            prices={"GLD": {"price": 250.0, "change_1d_pct": 1.2}},
            crypto={"bitcoin": {"usd": 90000.0, "usd_24h_change": 3.5}},
            news_items=[{"ticker": "GLD", "title": "Gold climbs", "url": "https://gold.example.com/1"}],
        )
        selections = {
            "equities_metals": _sample_selection(max_output_tokens=1100),
            "crypto": _sample_selection(max_output_tokens=900),
        }
        started = 0
        both_started = asyncio.Event()
        captured_limits: dict[str, Any] = {}

        class _ParallelWorker:
            def __init__(self, bucket: str, selection: ModelSelection) -> None:
                self.bucket = bucket
                self.selection = selection

            async def invoke_async(self, prompt: str, *, limits: Any = None) -> Any:
                nonlocal started
                _ = prompt
                captured_limits[self.bucket] = limits
                started += 1
                if started >= 2:
                    both_started.set()
                await asyncio.wait_for(both_started.wait(), timeout=2.0)
                if self.bucket == "equities_metals":
                    digest = SpecialistDigest(
                        bucket="equities_metals",
                        summary="Gold rose 1.2%.",
                        key_moves=["GLD +1.2%"],
                        cited_urls=["https://gold.example.com/1", "https://fake.example.com/nope"],
                    )
                    return _fake_result(digest, 1250)
                digest = SpecialistDigest(
                    bucket="crypto",
                    summary="Bitcoin gained 3.5%.",
                    key_moves=["BTC +3.5%"],
                )
                return _fake_result(digest, 950)

        result = run_map_reduce(
            bundle,
            {},
            selections,
            agent_builder=lambda bucket, sel: _ParallelWorker(bucket, sel),
        )
        self.assertEqual(result.failed_buckets, [])
        self.assertEqual(result.fallback_slices, [])
        self.assertEqual(result.worker_tokens, 2200)
        self.assertEqual(len(result.digests), 2)

        by_bucket = {d.bucket: d for d in result.digests}
        self.assertFalse(by_bucket["equities_metals"].grounded)
        self.assertEqual(by_bucket["equities_metals"].cited_urls, ["https://gold.example.com/1"])
        self.assertTrue(by_bucket["crypto"].grounded)

        self.assertEqual(
            captured_limits["equities_metals"],
            {
                "turns": WORKER_MAX_TURNS,
                "total_tokens": WORKER_TOTAL_TOKENS,
                "output_tokens": 1100,
                "structured_output_attempts": WORKER_STRUCTURED_OUTPUT_ATTEMPTS,
            },
        )
        self.assertEqual(captured_limits["crypto"]["output_tokens"], 900)

        brief = format_map_reduce_brief(result)
        self.assertIn("Bucket: equities_metals (grounded=False)", brief)
        self.assertIn("Bucket: crypto (grounded=True)", brief)
        self.assertIn("GLD +1.2%", brief)
        self.assertEqual(format_map_reduce_brief(MapReduceResult()), "")

    def test_retryable_error_steps_down_once_and_non_retryable_falls_back(self) -> None:
        bundle = PrefetchBundle(
            prices={"MSFT": {"price": 420.0}},
            crypto={"solana": {"usd": 180.0}},
            rss_items=[{"title": "Fed minutes", "link": "https://fed.example.com/min"}],
        )
        sel = _sample_selection(
            model_spec="google/gemini-2.5-pro",
            thinking_level="high",
            fallback_chain=("google/gemini-2.5-flash", "google/gemini-3.5-flash-lite"),
        )
        attempts: dict[str, list[tuple[str, str]]] = {"equities_metals": [], "crypto": [], "macro_topics": []}

        class _StepDownWorker:
            def __init__(self, bucket: str, selection: ModelSelection) -> None:
                self.bucket = bucket
                self.selection = selection

            async def invoke_async(self, prompt: str, *, limits: Any = None) -> Any:
                _ = (prompt, limits)
                attempts[self.bucket].append((self.selection.model_spec, self.selection.thinking_level))
                if self.bucket == "equities_metals":
                    if len(attempts[self.bucket]) == 1:
                        raise ModelThrottledException("429 throttle")
                    return _fake_result(
                        SpecialistDigest(bucket="equities_metals", summary="MSFT steady on fallback."),
                        700,
                    )
                if self.bucket == "crypto":
                    raise genai_errors.APIError(429, {"error": {"message": "always throttled"}})
                raise ValueError("bad prompt")

        result = run_map_reduce(
            bundle,
            {},
            {"default": sel},
            agent_builder=lambda bucket, s: _StepDownWorker(bucket, s),
        )
        self.assertEqual(
            attempts["equities_metals"],
            [("google/gemini-2.5-pro", "high"), ("google/gemini-2.5-flash", "low")],
        )
        self.assertEqual(len(attempts["crypto"]), 2)
        self.assertEqual(len(attempts["macro_topics"]), 1)
        self.assertEqual([d.bucket for d in result.digests], ["equities_metals"])
        self.assertEqual(result.worker_tokens, 700)
        self.assertEqual(result.failed_buckets, ["crypto", "macro_topics"])
        self.assertEqual(len(result.fallback_slices), 2)
        self.assertTrue(all(len(s) <= FALLBACK_SLICE_MAX_CHARS + 32 for s in result.fallback_slices))

        brief = format_map_reduce_brief(result)
        self.assertIn("Fallback Raw Data:", brief)
        self.assertIn("[crypto]", brief)
        self.assertIn("[macro_topics]", brief)

    def test_invalid_structured_output_falls_back_and_works_inside_running_loop(self) -> None:
        bundle = PrefetchBundle(prices={"AAPL": {"price": 210.0}})
        sel = _sample_selection()

        class _InvalidOutputWorker:
            async def invoke_async(self, prompt: str, *, limits: Any = None) -> Any:
                _ = (prompt, limits)
                return _fake_result({"invalid": "shape"}, 410)

        async def _call_inside_loop() -> MapReduceResult:
            return run_map_reduce(
                bundle,
                {},
                {"equities_metals": sel},
                agent_builder=lambda bucket, s: _InvalidOutputWorker(),
            )

        result = asyncio.run(_call_inside_loop())
        self.assertEqual(result.digests, [])
        self.assertEqual(result.worker_tokens, 410)
        self.assertEqual(result.failed_buckets, ["equities_metals"])
        self.assertEqual(len(result.fallback_slices), 1)


class TestAgentFactoryMultiModelAndToolsOverride(unittest.TestCase):
    def test_build_agent_tools_override_subset_and_real_harness(self) -> None:
        with mock.patch.dict(os.environ, {"MARKET_AGENT_MODEL": "google/gemini-3.5-flash-lite"}, clear=False):
            agent = build_agent(
                tools_override=["read_profile", "send_email", "read_profile"],
                instructions_override="Custom synth instructions.",
                model_spec="google/gemini-2.5-flash",
                thinking_level="medium",
                max_output_tokens=2048,
            )

        self.assertEqual(set(agent.tool_names), {"read_profile", "send_email"})
        self.assertEqual(len(agent.tool_names), 2)
        self.assertIsInstance(agent.model, GeminiModel)
        self.assertEqual(agent.model.config["model_id"], "gemini-2.5-flash")
        self.assertEqual(agent.model.config["params"]["max_output_tokens"], 2048)
        self.assertEqual(agent.model.config["params"]["thinking_config"], {"thinking_level": "medium"})

    def test_build_agent_tools_override_rejects_unknown_and_string(self) -> None:
        with self.assertRaises(ValueError):
            build_agent(tools_override=["read_profile", "nonexistent_tool"])
        with self.assertRaises(ValueError):
            build_agent(tools_override="read_profile")

    def test_build_agent_default_13_tools_and_patch_seam(self) -> None:
        fake_agent = mock.MagicMock()
        fake_agent.tool_names = [t.tool_name for t in ALL_AGENT_TOOLS]
        fake_gemini = mock.MagicMock(return_value="patched-gemini")

        with (
            mock.patch.object(dispatcher, "GeminiModel", fake_gemini),
            mock.patch.object(dispatcher, "create_harness", return_value=fake_agent) as mock_create,
        ):
            build_agent(
                model_spec="google/gemini-2.5-pro",
                thinking_level="high",
                max_output_tokens=8192,
                instructions_override="Synthesizer prompt",
            )

        fake_gemini.assert_called_once_with(
            model_id="gemini-2.5-pro",
            params={"max_output_tokens": 8192, "thinking_config": {"thinking_level": "high"}},
        )
        kwargs = mock_create.call_args.kwargs
        self.assertEqual(kwargs["model"], "patched-gemini")
        self.assertEqual(kwargs["effort"], "auto")
        self.assertEqual(kwargs["instructions"], "Synthesizer prompt")
        self.assertEqual(len(kwargs["tools"]), 13)

        non_google_model, effort = _build_model_config(
            "anthropic/claude-sonnet-4-6",
            thinking_level="high",
            max_output_tokens=2048,
        )
        self.assertIsInstance(non_google_model, AnthropicModel)
        self.assertEqual(non_google_model.config["model_id"], "claude-sonnet-4-6")
        self.assertEqual(effort, "auto")

        mixed_case_model, mixed_effort = _build_model_config(
            "Google/gemini-2.5-flash",
            thinking_level="medium",
            max_output_tokens=2048,
        )
        self.assertIsInstance(mixed_case_model, GeminiModel)
        self.assertEqual(mixed_case_model.config["model_id"], "gemini-2.5-flash")
        self.assertEqual(mixed_effort, "auto")


if __name__ == "__main__":
    unittest.main()
