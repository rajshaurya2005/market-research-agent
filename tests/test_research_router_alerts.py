from __future__ import annotations

import os
import threading
import time
import unittest
from typing import Any
from unittest.mock import patch

import httpx

from market_agent.core.constants import DEFAULT_MODEL
from market_agent.db import get_current_user_id, use_user_context
from market_agent.jev_guard import GuardDecision, evidence_scope, get_evidence, record_evidence
from market_agent.research.alerts import evaluate_alert_triggers
from market_agent.research.model_router import (
    parse_allowed_models,
    resolve_tier_models,
    select_synth_model,
    select_worker_models,
    step_down_selection,
)
from market_agent.research.prefetch import format_prefetch_bundle, prefetch_research_bundle
from market_agent.research.router import resolve_effective_scope, route_tick, select_tools_for_mode
from market_agent.schemas.research import AlertThresholds, ModelSelection, PrefetchBundle
from market_agent.schemas.schedule import ScheduleScope
from market_agent.tools import ALL_AGENT_TOOLS

_ENV_KEYS = (
    "MARKET_AGENT_MODEL",
    "MARKET_AGENT_MODEL_FAST",
    "MARKET_AGENT_MODEL_STANDARD",
    "MARKET_AGENT_MODEL_DEEP",
    "MARKET_AGENT_ALLOWED_MODELS",
)


def _clean_env_patch(**overrides: str) -> Any:
    env = {k: "" for k in _ENV_KEYS}
    env.update(overrides)
    return patch.dict(os.environ, env, clear=False)


class TestModelRouter(unittest.TestCase):
    def test_env_tier_cascade_defaults_and_overrides(self) -> None:
        with _clean_env_patch():
            self.assertEqual(
                resolve_tier_models(),
                {"fast": DEFAULT_MODEL, "standard": DEFAULT_MODEL, "deep": DEFAULT_MODEL},
            )
            self.assertEqual(parse_allowed_models(), ())

        with _clean_env_patch(MARKET_AGENT_MODEL="google/base-model"):
            self.assertEqual(
                resolve_tier_models(),
                {"fast": "google/base-model", "standard": "google/base-model", "deep": "google/base-model"},
            )

        with _clean_env_patch(MARKET_AGENT_MODEL="google/capable", MARKET_AGENT_MODEL_FAST="google/cheap"):
            self.assertEqual(
                resolve_tier_models(),
                {"fast": "google/cheap", "standard": "google/capable", "deep": "google/capable"},
            )

        with _clean_env_patch(
            MARKET_AGENT_MODEL="google/base",
            MARKET_AGENT_MODEL_FAST="google/fast",
            MARKET_AGENT_MODEL_STANDARD="google/std",
            MARKET_AGENT_MODEL_DEEP="google/deep",
        ):
            self.assertEqual(
                resolve_tier_models(),
                {"fast": "google/fast", "standard": "google/std", "deep": "google/deep"},
            )
            deep_sel = select_synth_model(10, 0.8, False, False, is_tier_2=True)
            self.assertEqual(deep_sel.model_spec, "google/deep")
            self.assertEqual(deep_sel.fallback_chain, ("google/std", "google/fast"))
            std_sel = select_synth_model(6, 0.2, False, False, is_tier_2=False)
            self.assertEqual(std_sel.model_spec, "google/std")
            self.assertEqual(std_sel.fallback_chain, ("google/fast",))
            fast_sel = select_synth_model(2, 0.1, False, False, is_tier_2=False)
            self.assertEqual(fast_sel.model_spec, "google/fast")
            self.assertEqual(fast_sel.fallback_chain, ())

    def test_allowlist_enforcement_nearest_tier_and_first_allowed(self) -> None:
        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
            MARKET_AGENT_ALLOWED_MODELS="m/std, m/fast",
        ):
            deep_sel = select_synth_model(10, 0.8, False, False, is_tier_2=True)
            self.assertEqual(deep_sel.model_spec, "m/std")
            self.assertEqual(deep_sel.fallback_chain, ("m/fast",))

        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
            MARKET_AGENT_ALLOWED_MODELS="m/deep, m/fast",
        ):
            deep_sel = select_synth_model(10, 0.8, False, False, is_tier_2=True)
            self.assertEqual(deep_sel.model_spec, "m/deep")
            self.assertEqual(deep_sel.fallback_chain, ("m/fast",))
            std_sel = select_synth_model(6, 0.2, False, False, is_tier_2=False)
            self.assertEqual(std_sel.model_spec, "m/fast")
            self.assertEqual(std_sel.fallback_chain, ())

        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
            MARKET_AGENT_ALLOWED_MODELS="m/only-a, m/only-b",
        ):
            deep_sel = select_synth_model(10, 0.9, False, False, is_tier_2=True)
            self.assertEqual(deep_sel.model_spec, "m/only-a")
            self.assertEqual(deep_sel.fallback_chain, ())

    def test_complexity_routing_table_and_untrusted_pin(self) -> None:
        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
        ):
            pinned = select_synth_model(20, 0.95, False, True, is_tier_2=True, untrusted=True)
            self.assertEqual(pinned.tier, "fast")
            self.assertEqual(pinned.thinking_level, "low")
            self.assertEqual(pinned.max_output_tokens, 4096)

            pinned_settings = select_synth_model(20, 0.95, True, False, is_tier_2=True, untrusted=True)
            self.assertEqual(pinned_settings.tier, "fast")
            self.assertEqual(pinned_settings.thinking_level, "low")
            self.assertEqual(pinned_settings.max_output_tokens, 2048)

            settings = select_synth_model(12, 0.1, True, False, is_tier_2=False)
            self.assertEqual((settings.tier, settings.thinking_level, settings.max_output_tokens), ("fast", "low", 2048))

            small = select_synth_model(4, 0.39, False, False, is_tier_2=False)
            self.assertEqual((small.tier, small.thinking_level, small.max_output_tokens), ("fast", "low", 4096))

            std_low = select_synth_model(5, 0.3, False, False, is_tier_2=False)
            self.assertEqual((std_low.tier, std_low.thinking_level, std_low.max_output_tokens), ("standard", "low", 4096))

            std_med_score = select_synth_model(3, 0.45, False, False, is_tier_2=False)
            self.assertEqual((std_med_score.tier, std_med_score.thinking_level, std_med_score.max_output_tokens), ("standard", "medium", 4096))

            std_med_multi = select_synth_model(2, 0.1, False, True, is_tier_2=False)
            self.assertEqual((std_med_multi.tier, std_med_multi.thinking_level, std_med_multi.max_output_tokens), ("standard", "medium", 4096))

            t2_med = select_synth_model(10, 0.69, False, False, is_tier_2=True)
            self.assertEqual((t2_med.tier, t2_med.thinking_level, t2_med.max_output_tokens), ("deep", "medium", 8192))

            t2_high = select_synth_model(10, 0.7, False, False, is_tier_2=True)
            self.assertEqual((t2_high.tier, t2_high.thinking_level, t2_high.max_output_tokens), ("deep", "high", 8192))

    def test_select_worker_models_and_upgrade_pin(self) -> None:
        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
        ):
            buckets = ["equities_metals", "crypto", "catalysts_synthesis"]
            normal = select_worker_models(buckets, deep_score=0.5, untrusted=False)
            for b in buckets:
                self.assertEqual((normal[b].tier, normal[b].thinking_level, normal[b].max_output_tokens), ("fast", "low", 1024))

            upgraded = select_worker_models(buckets, deep_score=0.8, untrusted=False)
            self.assertEqual(upgraded["equities_metals"].tier, "fast")
            self.assertEqual((upgraded["catalysts_synthesis"].tier, upgraded["catalysts_synthesis"].thinking_level, upgraded["catalysts_synthesis"].max_output_tokens), ("standard", "low", 1024))

            pinned = select_worker_models(buckets, deep_score=0.95, untrusted=True)
            self.assertEqual(pinned["catalysts_synthesis"].tier, "fast")

    def test_step_down_selection(self) -> None:
        sel = ModelSelection(
            tier="deep",
            model_spec="m/deep",
            thinking_level="high",
            max_output_tokens=8192,
            fallback_chain=("m/deep", "m/std", "m/fast"),
            reason="tier_2_synth",
        )
        step1 = step_down_selection(sel)
        self.assertIsNotNone(step1)
        assert step1 is not None
        self.assertEqual(step1.model_spec, "m/std")
        self.assertEqual(step1.thinking_level, "low")
        self.assertEqual(step1.fallback_chain, ("m/fast",))
        self.assertEqual(step1.max_output_tokens, 8192)

        step2 = step_down_selection(step1)
        self.assertIsNotNone(step2)
        assert step2 is not None
        self.assertEqual(step2.model_spec, "m/fast")
        self.assertEqual(step2.thinking_level, "low")
        self.assertEqual(step2.fallback_chain, ())

        self.assertIsNone(step_down_selection(step2))


class TestRouter(unittest.TestCase):
    def _sample_profile(self) -> dict[str, Any]:
        return {
            "tracking": {
                "tickers": [{"symbol": "AAPL"}, {"symbol": "MSFT"}],
                "crypto_ids": ["bitcoin"],
                "spot_metals": ["XAU"],
                "topics": ["Fed rates"],
                "news_feeds": [{"name": "Reuters", "url": "https://example.com/rss"}],
            }
        }

    def test_resolve_effective_scope_fallback_and_merge(self) -> None:
        profile = self._sample_profile()
        fallback_scope = resolve_effective_scope(profile, [], [])
        self.assertEqual(fallback_scope["tickers"], ["AAPL", "MSFT"])
        self.assertEqual(fallback_scope["crypto"], ["bitcoin"])
        self.assertEqual(fallback_scope["spot_metals"], ["XAU"])
        self.assertEqual(fallback_scope["topics"], ["Fed rates"])
        self.assertEqual(len(fallback_scope["news_feeds"]), 1)
        self.assertEqual(fallback_scope["instructions"], "")

        narrow = [{"id": "s1", "scope": {"tickers": ["NVDA"], "instructions": "Watch earnings"}}]
        scoped = resolve_effective_scope(profile, narrow, [])
        self.assertEqual(scoped["tickers"], ["NVDA"])
        self.assertEqual(scoped["crypto"], ["bitcoin"])
        self.assertEqual(scoped["topics"], ["Fed rates"])
        self.assertEqual(scoped["instructions"], "Watch earnings")

        pydantic_sched = [
            {"id": "s2", "scope": ScheduleScope(tickers=["TSLA"], topics=["EV sales"], instructions="Compare margins")}
        ]
        merged = resolve_effective_scope(profile, narrow + pydantic_sched, [])
        self.assertEqual(merged["tickers"], ["NVDA", "TSLA"])
        self.assertEqual(merged["topics"], ["EV sales"])
        self.assertIn("Watch earnings", merged["instructions"])
        self.assertIn("Compare margins", merged["instructions"])

        with_unscoped = resolve_effective_scope(profile, narrow + [{"id": "s3", "scope": None}], [])
        self.assertEqual(with_unscoped["tickers"], ["AAPL", "MSFT", "NVDA"])

        empty_scope = {"tickers": [], "crypto_ids": [], "spot_metals": [], "topics": [], "instructions": "  "}
        with_empty_scope = resolve_effective_scope(profile, narrow + [{"id": "s4", "scope": empty_scope}], [])
        self.assertEqual(with_empty_scope["tickers"], ["AAPL", "MSFT", "NVDA"])

    def test_select_tools_for_mode_invariants(self) -> None:
        valid_names = {t.tool_name for t in ALL_AGENT_TOOLS}
        self.assertEqual(select_tools_for_mode("tier_0b", True, False, False), ())

        settings_tools = select_tools_for_mode("tier_1", True, True, False)
        self.assertTrue(set(settings_tools).issubset(valid_names))
        self.assertIn("update_profile", settings_tools)
        self.assertIn("send_email", settings_tools)
        self.assertIn("check_inbox", settings_tools)
        for banned in ("get_market_snapshot", "get_topic_news", "get_ticker_news", "get_crypto_pulse", "web_search"):
            self.assertNotIn(banned, settings_tools)

        t1_no_web = select_tools_for_mode("tier_1", False, False, False)
        self.assertTrue(set(t1_no_web).issubset(valid_names))
        self.assertNotIn("web_search", t1_no_web)
        self.assertIn("get_market_snapshot", t1_no_web)
        self.assertIn("check_inbox", t1_no_web)

        t1_web = select_tools_for_mode("tier_1", True, False, False)
        self.assertIn("web_search", t1_web)

        t1_untrusted = select_tools_for_mode("tier_1", True, False, True)
        self.assertNotIn("web_search", t1_untrusted)

        t2_web = select_tools_for_mode("tier_2", True, False, False)
        self.assertTrue(set(t2_web).issubset(valid_names))
        self.assertIn("web_search", t2_web)
        self.assertIn("check_inbox", t2_web)

        t2_untrusted = select_tools_for_mode("tier_2", True, False, True)
        self.assertNotIn("web_search", t2_untrusted)
        self.assertIn("get_market_snapshot", t2_untrusted)

    def test_route_tick_tiers_escape_hatch_and_untrusted_pin(self) -> None:
        profile = self._sample_profile()
        with _clean_env_patch(
            MARKET_AGENT_MODEL_FAST="m/fast",
            MARKET_AGENT_MODEL_STANDARD="m/std",
            MARKET_AGENT_MODEL_DEEP="m/deep",
        ):
            t0b = route_tick(profile, [{"id": "a1", "alert_only": True}], [])
            self.assertEqual(t0b.tier, "tier_0b")
            self.assertEqual(t0b.tools, ())
            self.assertFalse(t0b.allow_web_search)
            self.assertFalse(t0b.untrusted_pinned)
            self.assertEqual(t0b.synth_model.tier, "fast")
            self.assertEqual(t0b.synth_model.thinking_level, "low")
            self.assertNotEqual(t0b.synth_model.reason, "untrusted_pin")

            t0b_untrusted = route_tick(profile, [{"id": "a1", "alert_only": True}], [], untrusted=True)
            self.assertEqual(t0b_untrusted.tier, "tier_0b")
            self.assertTrue(t0b_untrusted.untrusted_pinned)
            self.assertEqual(t0b_untrusted.synth_model.reason, "untrusted_pin")

            not_t0b = route_tick(profile, [{"id": "a1", "alert_only": True}], [{"body": "status?"}])
            self.assertEqual(not_t0b.tier, "tier_1")
            self.assertTrue(not_t0b.allow_web_search)

            routine_sched = route_tick(profile, [{"id": "d1", "alert_only": False}], [])
            self.assertEqual(routine_sched.tier, "tier_1")
            self.assertFalse(routine_sched.allow_web_search)
            self.assertNotIn("web_search", routine_sched.tools)

            instr_sched = route_tick(
                profile,
                [{"id": "d2", "alert_only": False, "scope": {"instructions": "Search Fed reaction"}}],
                [],
            )
            self.assertTrue(instr_sched.allow_web_search)
            self.assertIn("web_search", instr_sched.tools)

            big_profile = {
                "tracking": {
                    "tickers": [f"T{i}" for i in range(9)],
                    "crypto_ids": ["bitcoin"],
                    "topics": ["macro"],
                    "news_feeds": [],
                }
            }
            t2 = route_tick(big_profile, [{"id": "d3", "alert_only": False}], [])
            self.assertEqual(t2.tier, "tier_2")
            self.assertEqual(t2.synth_model.tier, "deep")
            self.assertIn("equities_metals", t2.worker_models)
            self.assertIn("crypto", t2.worker_models)
            self.assertIn("macro_topics", t2.worker_models)
            self.assertIn("catalysts_synthesis", t2.worker_models)

            t2_deep = route_tick(profile, [], [{"body": "deep dive"}], triage_meta={"triage_deep_research": 0.85})
            self.assertEqual(t2_deep.tier, "tier_2")
            self.assertEqual(t2_deep.synth_model.thinking_level, "high")
            self.assertEqual(t2_deep.worker_models["catalysts_synthesis"].tier, "standard")
            self.assertTrue(t2_deep.allow_web_search)

            pinned = route_tick(
                big_profile,
                [],
                [{"body": "deep dive", "security_status": "untrusted_review"}],
                triage_meta={"triage_deep_research": 0.95},
            )
            self.assertEqual(pinned.tier, "tier_1")
            self.assertTrue(pinned.untrusted_pinned)
            self.assertFalse(pinned.allow_web_search)
            self.assertNotIn("web_search", pinned.tools)
            self.assertEqual(pinned.synth_model.tier, "fast")
            self.assertEqual(pinned.synth_model.thinking_level, "low")
            self.assertEqual(pinned.worker_models, {})

            settings = route_tick(
                big_profile,
                [],
                [{"body": "change tone"}],
                triage_meta={"triage_settings_only": 0.9},
            )
            self.assertEqual(settings.tier, "tier_1")
            self.assertFalse(settings.allow_web_search)
            self.assertEqual(settings.synth_model.max_output_tokens, 2048)
            self.assertNotIn("get_market_snapshot", settings.tools)


class TestPrefetch(unittest.TestCase):
    def test_concurrent_context_propagation_and_evidence_thread_safety(self) -> None:
        observed_users: list[str] = []
        obs_lock = threading.Lock()

        def fake_quotes(tickers: list[str], spot_metals: list[str], record: bool = True) -> dict[str, Any]:
            with obs_lock:
                observed_users.append(get_current_user_id())
            time.sleep(0.01)
            payload = {
                "quotes": [{"ticker": sym, "price": 100.0 + idx, "change_1d_pct": 1.5} for idx, sym in enumerate(tickers)],
                "spot_metals": {m: {"symbol": m, "price": 2500.0} for m in spot_metals},
            }
            if record:
                record_evidence("get_market_snapshot", payload)
            return payload

        def fake_crypto(coins: list[str], include_trending: bool = False, record: bool = True) -> dict[str, Any]:
            with obs_lock:
                observed_users.append(get_current_user_id())
            time.sleep(0.01)
            payload = {"coins": {c: {"usd": 65000.0, "usd_24h_change": 2.4} for c in coins}}
            if record:
                record_evidence("get_crypto_pulse", payload)
            return payload

        def fake_news(ticker: str, max_items: int = 3, record: bool = True) -> dict[str, Any]:
            with obs_lock:
                observed_users.append(get_current_user_id())
            time.sleep(0.01)
            payload = {
                "ticker": ticker,
                "stories": [{"title": f"{ticker} headline", "source": "Wire", "link": f"https://example.com/{ticker}"}],
            }
            if record:
                record_evidence("get_ticker_news", payload)
            return payload

        def fake_rss(
            topics: list[str],
            include_profile_feeds: bool = True,
            custom_feeds: list[Any] | None = None,
            record: bool = True,
        ) -> dict[str, Any]:
            with obs_lock:
                observed_users.append(get_current_user_id())
            time.sleep(0.01)
            payload = {"news": {"topic:macro": [{"title": "CPI eases", "link": "https://example.com/cpi"}]}}
            if record:
                record_evidence("get_topic_news", payload)
            return payload

        scope = {
            "tickers": ["AAPL", "MSFT", "NVDA"],
            "spot_metals": ["XAU"],
            "crypto": ["bitcoin"],
            "topics": ["macro"],
            "news_feeds": [],
        }
        with (
            use_user_context("alice"),
            evidence_scope(),
            patch("market_agent.research.prefetch.fetch_quotes_data", side_effect=fake_quotes),
            patch("market_agent.research.prefetch.fetch_crypto_data", side_effect=fake_crypto),
            patch("market_agent.research.prefetch.fetch_news_items", side_effect=fake_news),
            patch("market_agent.research.prefetch.fetch_rss_items", side_effect=fake_rss),
        ):
            bundle = prefetch_research_bundle(scope, max_workers=4)
            evidence = get_evidence()

        self.assertEqual(len(observed_users), 6)
        self.assertEqual(set(observed_users), {"alice"})
        self.assertEqual(len(evidence), 6)
        self.assertIn("AAPL", bundle.prices)
        self.assertIn("XAU", bundle.prices)
        self.assertIn("bitcoin", bundle.crypto)
        self.assertEqual(len(bundle.news_items), 3)
        self.assertEqual(len(bundle.rss_items), 1)
        self.assertEqual(bundle.errors, [])
        self.assertIn("AAPL", bundle.compact_text)
        self.assertIn("bitcoin", bundle.compact_text)

    def test_partial_failure_resilience_and_relevance_filter(self) -> None:
        scope = {"tickers": ["AAPL", "BAD"], "crypto": ["bitcoin"], "topics": ["Fed"], "news_feeds": []}

        def fake_quotes(tickers: list[str], spot_metals: list[str], record: bool = True) -> dict[str, Any]:
            raise TimeoutError("quotes timed out")

        def fake_crypto(coins: list[str], include_trending: bool = False, record: bool = True) -> dict[str, Any]:
            return {"coins": {"bitcoin": {"usd": 70000.0, "usd_24h_change": -1.2}}}

        def fake_news(ticker: str, max_items: int = 3, record: bool = True) -> dict[str, Any]:
            if ticker == "BAD":
                raise OSError("network reset")
            return {"ticker": ticker, "stories": [{"title": "Apple launches chip", "summary": "AI"}]}

        def fake_rss(**kwargs: Any) -> dict[str, Any]:
            return {"news": {"topic:Fed": [{"title": "Fed holds rates"}, {"title": "Irrelevant sports"}]}}

        def fake_screen(source: str, items: list[dict[str, Any]], **kwargs: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
            kept = [item for item in items if "Irrelevant" not in item.get("title", "")]
            dropped = [item for item in items if "Irrelevant" in item.get("title", "")]
            return kept, dropped, None

        with (
            patch("market_agent.research.prefetch.fetch_quotes_data", side_effect=fake_quotes),
            patch("market_agent.research.prefetch.fetch_crypto_data", side_effect=fake_crypto),
            patch("market_agent.research.prefetch.fetch_news_items", side_effect=fake_news),
            patch("market_agent.research.prefetch.fetch_rss_items", side_effect=fake_rss),
            patch("market_agent.jev_guard.screen_external_items", side_effect=fake_screen) as screen_mock,
        ):
            bundle = prefetch_research_bundle(scope, max_workers=4, relevance_context="AAPL and Fed", min_relevance=0.5)

        screen_mock.assert_called_once()
        self.assertEqual(bundle.prices, {})
        self.assertIn("bitcoin", bundle.crypto)
        self.assertEqual(len(bundle.news_items), 1)
        self.assertEqual(len(bundle.rss_items), 1)
        self.assertEqual(bundle.rss_items[0]["title"], "Fed holds rates")
        self.assertEqual(len(bundle.errors), 2)
        self.assertTrue(any("quotes timed out" in e for e in bundle.errors))
        self.assertTrue(any("network reset" in e for e in bundle.errors))

        truncated = format_prefetch_bundle(bundle, max_chars=40)
        self.assertLessEqual(len(truncated), 40)
        self.assertTrue(truncated.endswith("..."))

        tiny = format_prefetch_bundle(bundle, max_chars=2)
        self.assertEqual(len(tiny), 2)
        self.assertNotEqual(tiny, "...")

        with (
            patch("market_agent.research.prefetch.fetch_quotes_data", side_effect=httpx.ConnectError("conn fail")),
            patch("market_agent.research.prefetch.fetch_crypto_data", side_effect=TypeError("bad type")),
            patch("market_agent.research.prefetch.fetch_news_items", side_effect=AttributeError("missing attr")),
            patch("market_agent.research.prefetch.fetch_rss_items", side_effect=fake_rss),
        ):
            resilient = prefetch_research_bundle(scope, max_workers=4)
        self.assertEqual(len(resilient.rss_items), 2)
        self.assertEqual(len(resilient.errors), 4)


class TestAlerts(unittest.TestCase):
    def test_numeric_pct_above_below_and_threshold_merging(self) -> None:
        bundle = PrefetchBundle(
            prices={"AAPL": {"price": 215.0, "change_1d_pct": -4.2}, "MSFT": {"price": 380.0, "change_1d_pct": 0.5}},
            crypto={"bitcoin": {"usd": 58000.0, "usd_24h_change": 6.1}},
            news_items=[],
            rss_items=[],
        )
        schedules = [
            {
                "id": "a1",
                "alert_only": True,
                "alert_thresholds": {"pct_change_1d": 5.0, "price_above": {"AAPL": 220.0}, "price_below": {"BITCOIN": 59000.0}},
            },
            {
                "id": "a2",
                "alert_only": True,
                "alert_thresholds": AlertThresholds(pct_change_1d=4.0, price_above={"AAPL": 210.0}),
            },
            {
                "id": "ignored",
                "alert_only": False,
                "alert_thresholds": {"pct_change_1d": 0.1},
            },
        ]
        with patch("market_agent.jev_guard.screen_alert_catalysts") as cat_mock:
            res = evaluate_alert_triggers(bundle, schedules, "Tech and crypto investor")

        cat_mock.assert_not_called()
        self.assertTrue(res.triggered)
        self.assertFalse(res.jev_outage)
        self.assertEqual(res.catalyst_triggers, [])
        joined = "\n".join(res.numeric_triggers)
        self.assertIn("AAPL: 1D move -4.20%", joined)
        self.assertIn("AAPL: price $215.00 >= above $210.00", joined)
        self.assertIn("bitcoin: 1D move +6.10%", joined)
        self.assertIn("bitcoin: price $58000.00 <= below $59000.00", joined)
        self.assertNotIn("MSFT", joined)

    def test_jev_catalyst_wake_and_quiet_tick(self) -> None:
        bundle = PrefetchBundle(
            prices={"AAPL": {"price": 190.0, "change_1d_pct": 0.4}},
            news_items=[{"title": "AAPL announces surprise acquisition"}],
            rss_items=[{"title": "Routine market close wrap"}],
        )
        schedules = [{"id": "a1", "alert_only": True, "alert_thresholds": {"pct_change_1d": 5.0, "catalyst_threshold": 0.65}}]
        wake_decision = GuardDecision(
            action="allow",
            reason="ok",
            scores={"catalyst_0": 0.89, "catalyst_1": 0.12},
            metadata={"triggered_indices": [0], "max_score": 0.89, "scores": {"catalyst_0": 0.89, "catalyst_1": 0.12}, "jev_outage": False},
        )
        with patch("market_agent.jev_guard.screen_alert_catalysts", return_value=wake_decision) as cat_mock:
            res = evaluate_alert_triggers(bundle, schedules, "AAPL investor")

        cat_mock.assert_called_once()
        self.assertEqual(len(cat_mock.call_args.args[0]), 2)
        self.assertEqual(cat_mock.call_args.kwargs["threshold"], 0.65)
        self.assertTrue(res.triggered)
        self.assertFalse(res.jev_outage)
        self.assertEqual(res.numeric_triggers, [])
        self.assertEqual(len(res.catalyst_triggers), 1)
        self.assertIn("surprise acquisition", res.catalyst_triggers[0])

        quiet_decision = GuardDecision(
            action="allow",
            reason="ok",
            metadata={"triggered_indices": [], "max_score": 0.2, "scores": {"catalyst_0": 0.2}, "jev_outage": False},
        )
        with patch("market_agent.jev_guard.screen_alert_catalysts", return_value=quiet_decision):
            quiet_res = evaluate_alert_triggers(bundle, schedules, "AAPL investor")
        self.assertFalse(quiet_res.triggered)
        self.assertFalse(quiet_res.jev_outage)

    def test_numeric_wake_during_jev_outage_and_quiet_outage(self) -> None:
        outage_decision = GuardDecision(
            action="defer",
            reason="guard_api_error",
            transient=True,
            metadata={"triggered_indices": [], "max_score": 0.0, "scores": {}, "jev_outage": True},
        )
        schedules = [{"id": "a1", "alert_only": True, "alert_thresholds": {"pct_change_1d": 3.0}}]

        breach_bundle = PrefetchBundle(
            prices={"NVDA": {"price": 120.0, "change_1d_pct": -5.5}},
            news_items=[{"title": "NVDA guidance update"}],
        )
        with patch("market_agent.jev_guard.screen_alert_catalysts", return_value=outage_decision):
            wake_res = evaluate_alert_triggers(breach_bundle, schedules, "NVDA investor")
        self.assertTrue(wake_res.triggered)
        self.assertTrue(wake_res.jev_outage)
        self.assertEqual(len(wake_res.numeric_triggers), 1)

        calm_bundle = PrefetchBundle(
            prices={"NVDA": {"price": 120.0, "change_1d_pct": 0.5}},
            news_items=[{"title": "NVDA routine note"}],
        )
        with patch("market_agent.jev_guard.screen_alert_catalysts", return_value=outage_decision):
            calm_res = evaluate_alert_triggers(calm_bundle, schedules, "NVDA investor")
        self.assertFalse(calm_res.triggered)
        self.assertTrue(calm_res.jev_outage)


if __name__ == "__main__":
    unittest.main()
