from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
import unittest
from typing import Any
from unittest import mock

from google.genai import errors as genai_errors
from strands.hooks import AfterToolCallEvent, BeforeModelCallEvent, BeforeToolCallEvent
from strands.models.anthropic import AnthropicModel
from strands.models.gemini import GeminiModel
from strands.types.exceptions import ModelThrottledException

from market_agent import dispatcher
import market_agent.research as research_pkg
from market_agent.config_store import load_profile, mutate_profile
from market_agent.db import (
    INBOUND_DAILY_LIMIT,
    INBOUND_HOURLY_LIMIT,
    get_processed_email_ids,
    record_rate_limit_event,
)
from market_agent.schemas.research import (
    AlertCheckResult,
    MapReduceResult,
    PrefetchBundle,
    SpecialistDigest,
)
from tests.helpers import TempDbTestCase
from market_agent.dispatcher import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_THINKING_LEVEL,
    INBOUND_LLM_RATE_BUCKET,
    UNIVERSAL_OPERATING_RULES,
    ExecutionBudgetHook,
    MultiUserDispatcher,
    aggregate_triage_meta,
    build_agent,
    extract_clean_reply_text,
    parse_quick_command,
    run_user_tick,
)
from market_agent.scheduler import format_utc_iso
from market_agent.tools import ALL_AGENT_TOOLS


class _FakeAgentContext:
    def __init__(self, on_call=None) -> None:
        self.on_call = on_call
        self.prompts: list[str] = []

    def __enter__(self) -> "_FakeAgentContext":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.on_call is not None:
            return self.on_call(prompt)
        return "ok"


class TestHarnessLockdownAndBudget(unittest.TestCase):
    def test_real_build_agent_lockdown_and_exact_13_tools(self) -> None:
        with mock.patch.dict(os.environ, {"MARKET_AGENT_MODEL": "google/gemini-3.5-flash-lite"}, clear=False):
            agent = build_agent(session_id="ignored-for-tick")

        expected_names = {t.tool_name for t in ALL_AGENT_TOOLS}
        self.assertEqual(len(expected_names), 13)
        self.assertEqual(set(agent.tool_names), expected_names)
        self.assertEqual(len(agent.tool_names), 13)
        self.assertIsInstance(agent.model, GeminiModel)
        self.assertEqual(agent.model.config["model_id"], "gemini-3.5-flash-lite")
        self.assertEqual(agent.model.config["params"]["max_output_tokens"], DEFAULT_MAX_OUTPUT_TOKENS)
        self.assertEqual(
            agent.model.config["params"]["thinking_config"],
            {"thinking_level": DEFAULT_THINKING_LEVEL},
        )
        self.assertIsNone(getattr(agent, "_session_manager", None))
        self.assertIsNone(getattr(agent, "_memory_manager", None))

    def test_build_agent_passes_explicit_lockdown_kwargs(self) -> None:
        fake_agent = mock.MagicMock()
        fake_agent.tool_names = [t.tool_name for t in ALL_AGENT_TOOLS]

        with (
            mock.patch.dict(os.environ, {"MARKET_AGENT_MODEL": "google/gemini-3.5-flash-lite"}, clear=False),
            mock.patch.object(dispatcher, "create_harness", return_value=fake_agent) as mock_create,
        ):
            build_agent(session_id="user-alice")

        kwargs = mock_create.call_args.kwargs
        self.assertIsInstance(kwargs["model"], GeminiModel)
        self.assertEqual(kwargs["effort"], "auto")
        self.assertEqual(kwargs["builtin_tools"], [])
        self.assertEqual(kwargs["builtin_plugins"], [])
        self.assertIs(kwargs["background_tasks"], False)
        self.assertIs(kwargs["caching"], False)
        self.assertIs(kwargs["context_manager"], False)
        self.assertIs(kwargs["memory"], False)
        self.assertIs(kwargs["skills"], False)
        self.assertIs(kwargs["session"], False)
        self.assertEqual(len(kwargs["hooks"]), 1)
        self.assertIsInstance(kwargs["hooks"][0], ExecutionBudgetHook)

    def test_build_agent_opt_in_session_and_non_google_model(self) -> None:
        fake_agent = mock.MagicMock()
        fake_agent.tool_names = [t.tool_name for t in ALL_AGENT_TOOLS]

        with (
            mock.patch.dict(os.environ, {"MARKET_AGENT_MODEL": "anthropic/claude-sonnet-4-6"}, clear=False),
            mock.patch.object(dispatcher, "create_harness", return_value=fake_agent) as mock_create,
        ):
            build_agent(session_id="cli-session", use_session=True)

        kwargs = mock_create.call_args.kwargs
        self.assertIsInstance(kwargs["model"], AnthropicModel)
        self.assertEqual(kwargs["model"].config["model_id"], "claude-sonnet-4-6")
        self.assertEqual(kwargs["effort"], "auto")
        self.assertEqual(kwargs["session"], {"id": "cli-session"})
        self.assertIs(kwargs["caching"], False)

    def test_build_agent_rejects_unexpected_tool_registry(self) -> None:
        bad_agent = mock.MagicMock()
        bad_agent.tool_names = [t.tool_name for t in ALL_AGENT_TOOLS] + ["shell"]

        with mock.patch.object(dispatcher, "create_harness", return_value=bad_agent):
            with self.assertRaises(RuntimeError):
                build_agent()

    def test_execution_budget_hook_caps(self) -> None:
        hook = ExecutionBudgetHook(
            max_model_calls=2,
            max_tool_calls=5,
            max_web_search_calls=2,
            max_send_email_attempts=2,
            max_send_email_successes=1,
        )
        dummy_agent = mock.MagicMock()

        for _ in range(2):
            ev = BeforeModelCallEvent(agent=dummy_agent)
            hook.on_before_model_call(ev)
            self.assertIs(ev.cancel, False)

        ev3 = BeforeModelCallEvent(agent=dummy_agent)
        hook.on_before_model_call(ev3)
        self.assertIsInstance(ev3.cancel, str)
        self.assertEqual(hook.model_calls, 2)

        for idx in range(2):
            tev = BeforeToolCallEvent(
                agent=dummy_agent,
                selected_tool=None,
                tool_use={"toolUseId": f"ws-{idx}", "name": "web_search", "input": {}},
                invocation_state={},
            )
            hook.on_before_tool_call(tev)
            self.assertIs(tev.cancel_tool, False)

        ws_blocked = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "ws-3", "name": "web_search", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(ws_blocked)
        self.assertIsInstance(ws_blocked.cancel_tool, str)
        self.assertEqual(hook.tool_calls, 2)
        self.assertEqual(hook.web_search_calls, 2)

        se1 = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "se-1", "name": "send_email", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(se1)
        self.assertIs(se1.cancel_tool, False)
        hook.on_after_tool_call(
            AfterToolCallEvent(
                agent=dummy_agent,
                selected_tool=None,
                tool_use={"toolUseId": "se-1", "name": "send_email", "input": {}},
                invocation_state={},
                result={"status": "success", "content": [{"text": json.dumps({"status": "blocked"})}]},
            )
        )
        self.assertEqual(hook.send_email_successes, 0)

        se2 = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "se-2", "name": "send_email", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(se2)
        self.assertIs(se2.cancel_tool, False)
        hook.on_after_tool_call(
            AfterToolCallEvent(
                agent=dummy_agent,
                selected_tool=None,
                tool_use={"toolUseId": "se-2", "name": "send_email", "input": {}},
                invocation_state={},
                result={"status": "success", "content": [{"text": json.dumps({"status": "sent"})}]},
            )
        )
        self.assertEqual(hook.send_email_successes, 1)

        se3 = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "se-3", "name": "send_email", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(se3)
        self.assertIsInstance(se3.cancel_tool, str)
        self.assertEqual(hook.tool_calls, 4)

        ok_read = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "rp-1", "name": "read_profile", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(ok_read)
        self.assertIs(ok_read.cancel_tool, False)
        self.assertEqual(hook.tool_calls, 5)

        over_total = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "rp-2", "name": "read_profile", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(over_total)
        self.assertIsInstance(over_total.cancel_tool, str)

    def test_send_email_two_blocked_attempts_cap(self) -> None:
        hook = ExecutionBudgetHook(max_send_email_attempts=2, max_send_email_successes=1)
        dummy_agent = mock.MagicMock()

        for idx in range(2):
            ev = BeforeToolCallEvent(
                agent=dummy_agent,
                selected_tool=None,
                tool_use={"toolUseId": f"se-blk-{idx}", "name": "send_email", "input": {}},
                invocation_state={},
            )
            hook.on_before_tool_call(ev)
            self.assertIs(ev.cancel_tool, False)
            hook.on_after_tool_call(
                AfterToolCallEvent(
                    agent=dummy_agent,
                    selected_tool=None,
                    tool_use={"toolUseId": f"se-blk-{idx}", "name": "send_email", "input": {}},
                    invocation_state={},
                    result={"status": "success", "content": [{"text": json.dumps({"status": "blocked"})}]},
                )
            )

        self.assertEqual(hook.send_email_attempts, 2)
        self.assertEqual(hook.send_email_successes, 0)

        ev3 = BeforeToolCallEvent(
            agent=dummy_agent,
            selected_tool=None,
            tool_use={"toolUseId": "se-blk-3", "name": "send_email", "input": {}},
            invocation_state={},
        )
        hook.on_before_tool_call(ev3)
        self.assertIsInstance(ev3.cancel_tool, str)
        self.assertIn("send_email_attempt_cap", hook.cancelled_events)

    def test_budget_hook_invoked_via_real_agent_hook_registry(self) -> None:
        hook = ExecutionBudgetHook(max_model_calls=1, max_web_search_calls=1)
        with mock.patch.dict(os.environ, {"MARKET_AGENT_MODEL": "google/gemini-3.5-flash-lite"}, clear=False):
            agent = build_agent(budget_hook=hook)

        ev1, _ = agent.hooks.invoke_callbacks(BeforeModelCallEvent(agent=agent))
        self.assertIs(ev1.cancel, False)
        ev2, _ = agent.hooks.invoke_callbacks(BeforeModelCallEvent(agent=agent))
        self.assertIsInstance(ev2.cancel, str)

        ws1, _ = agent.hooks.invoke_callbacks(
            BeforeToolCallEvent(
                agent=agent,
                selected_tool=None,
                tool_use={"toolUseId": "ws-1", "name": "web_search", "input": {}},
                invocation_state={},
            )
        )
        self.assertIs(ws1.cancel_tool, False)
        ws2, _ = agent.hooks.invoke_callbacks(
            BeforeToolCallEvent(
                agent=agent,
                selected_tool=None,
                tool_use={"toolUseId": "ws-2", "name": "web_search", "input": {}},
                invocation_state={},
            )
        )
        self.assertIsInstance(ws2.cancel_tool, str)

    def test_universal_operating_rules_concise_and_safe(self) -> None:
        self.assertNotIn("#", UNIVERSAL_OPERATING_RULES)
        self.assertIn("Never create unrequested schedules", UNIVERSAL_OPERATING_RULES)
        self.assertIn("web_search", UNIVERSAL_OPERATING_RULES)
        self.assertIn("untrusted_review", UNIVERSAL_OPERATING_RULES)
        self.assertLess(len(UNIVERSAL_OPERATING_RULES), 1800)


class TestReplyCleaningAndFastPaths(TempDbTestCase):
    default_user = ("alice", "alice@example.com", "alice@agent.example.com", "UTC")

    def extra_env(self) -> dict[str, str]:
        return {
            "MARKET_AGENT_DRY_RUN": "0",
            "SCHEDULE_LEAD_TIME_SECONDS": "60",
        }

    def _complete_onboarding_with_schedules(self, *, next_run_iso: str) -> None:
        def _mut(profile: dict[str, Any]) -> dict[str, Any]:
            profile["agent"]["name"] = "Atlas"
            profile["onboarding"]["completed"] = True
            profile["onboarding"]["intro_sent_at"] = "2026-01-01T00:00:00+00:00"
            profile["schedules"] = [
                {
                    "id": "gold-2h",
                    "label": "Gold 2h",
                    "enabled": True,
                    "kind": "interval",
                    "every_minutes": 120,
                    "timezone": "UTC",
                    "days": ["all"],
                    "last_run_at": None,
                    "next_run_at": next_run_iso,
                },
                {
                    "id": "done-once",
                    "label": "Done Reminder",
                    "enabled": False,
                    "kind": "once",
                    "run_at": "2026-01-02T10:00:00+00:00",
                    "timezone": "UTC",
                    "days": ["all"],
                    "last_run_at": "2026-01-02T10:00:00+00:00",
                    "next_run_at": None,
                },
            ]
            return profile

        mutate_profile(_mut, user_id="alice", db_path=self.db_path)

    def test_reply_cleaning_and_strict_command_parsing(self) -> None:
        html_msg = {"html": "<p>PAUSE!</p><blockquote><p>Previous update</p></blockquote>"}
        self.assertEqual(parse_quick_command(extract_clean_reply_text(html_msg)), "PAUSE")

        doctype_html = {
            "html": "<!DOCTYPE html><!-- mso comment --><html><body><p>PAUSE</p></body></html>"
        }
        self.assertEqual(parse_quick_command(extract_clean_reply_text(doctype_html)), "PAUSE")

        doctype_empty = {"html": "<!DOCTYPE html><!-- only comment --><html><body></body></html>"}
        self.assertEqual(extract_clean_reply_text(doctype_empty), "")

        wrapped_quote = {
            "text": "resume.\n\nOn Mon, Apr 10, 2026 at 9:00 AM Agent <a@b.com>\nwrote:\n> old text\n-- \nAlice"
        }
        self.assertEqual(parse_quick_command(extract_clean_reply_text(wrapped_quote)), "RESUME")

        multi_word = {"text": "PAUSE gold schedule only"}
        self.assertIsNone(parse_quick_command(extract_clean_reply_text(multi_word)))

        empty_quote = {"text": "\n> quoted only\n-- \nSent from my iPhone"}
        self.assertEqual(extract_clean_reply_text(empty_quote), "")

    def test_zero_llm_onboarding_intro_and_dry_run(self) -> None:
        empty_inbox = {"status": "ok", "user_id": "alice", "unread_count": 0, "emails": []}

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=empty_inbox),
            mock.patch.object(
                dispatcher,
                "send_deterministic_email",
                return_value={"status": "preview_saved"},
            ) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            acted_dry = run_user_tick("alice", dry_run=True)

        self.assertTrue(acted_dry)
        mock_agent.assert_not_called()
        mock_send.assert_called_once()
        self.assertIsNone(load_profile(user_id="alice", db_path=self.db_path)["onboarding"]["intro_sent_at"])

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=empty_inbox),
            mock.patch.object(
                dispatcher,
                "send_deterministic_email",
                return_value={"status": "sent", "email_id": "em-1"},
            ) as mock_send_live,
            mock.patch.object(dispatcher, "build_agent") as mock_agent_live,
        ):
            acted_live = run_user_tick("alice", dry_run=False)

        self.assertTrue(acted_live)
        mock_agent_live.assert_not_called()
        mock_send_live.assert_called_once()
        self.assertIsNotNone(load_profile(user_id="alice", db_path=self.db_path)["onboarding"]["intro_sent_at"])

    def test_stop_command_pre_onboarding_skips_llm_and_intro(self) -> None:
        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-stop-pre-1",
                    "from": "alice@example.com",
                    "subject": "Stop",
                    "body": "STOP",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(
                dispatcher,
                "send_deterministic_email",
                return_value={"status": "sent"},
            ) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            acted = run_user_tick("alice")

        self.assertTrue(acted)
        mock_agent.assert_not_called()
        mock_send.assert_called_once()
        self.assertIn("Paused", mock_send.call_args.args[1])
        self.assertIn("em-stop-pre-1", get_processed_email_ids("alice", db_path=self.db_path))
        self.assertIsNone(load_profile(user_id="alice", db_path=self.db_path)["onboarding"]["intro_sent_at"])

    def test_pause_command_disables_schedules_and_blocks_same_tick_due_schedule(self) -> None:
        past_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5))
        self._complete_onboarding_with_schedules(next_run_iso=past_iso)

        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-pause-1",
                    "from": "alice@example.com",
                    "subject": "Re: Updates",
                    "body": "<p>PAUSE</p><blockquote>old</blockquote>",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(
                dispatcher,
                "send_deterministic_email",
                return_value={"status": "sent"},
            ) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            acted = run_user_tick("alice")

        self.assertTrue(acted)
        mock_agent.assert_not_called()
        mock_send.assert_called_once()
        self.assertIn("em-pause-1", get_processed_email_ids("alice", db_path=self.db_path))

        profile_after = load_profile(user_id="alice", db_path=self.db_path)
        for sched in profile_after["schedules"]:
            self.assertFalse(sched["enabled"])
            self.assertIsNone(sched["next_run_at"])

    def test_resume_command_reenables_recurring_but_keeps_completed_once_disabled(self) -> None:
        past_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5))
        self._complete_onboarding_with_schedules(next_run_iso=past_iso)
        mutate_profile(
            lambda p: {
                **p,
                "schedules": [
                    {**s, "enabled": False, "next_run_at": None} for s in p["schedules"]
                ],
            },
            user_id="alice",
            db_path=self.db_path,
        )

        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-resume-1",
                    "from": "alice@example.com",
                    "subject": "Re: Updates",
                    "body": "RESUME",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(
                dispatcher,
                "send_deterministic_email",
                return_value={"status": "sent"},
            ) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            acted = run_user_tick("alice")

        self.assertTrue(acted)
        mock_agent.assert_not_called()
        mock_send.assert_called_once()
        scheds = {s["id"]: s for s in load_profile(user_id="alice", db_path=self.db_path)["schedules"]}
        self.assertTrue(scheds["gold-2h"]["enabled"])
        self.assertIsNotNone(scheds["gold-2h"]["next_run_at"])
        self.assertFalse(scheds["done-once"]["enabled"])

    def test_empty_and_auto_reply_emails_skip_llm(self) -> None:
        future_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2))
        self._complete_onboarding_with_schedules(next_run_iso=future_iso)

        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 2,
            "emails": [
                {
                    "id": "em-empty-1",
                    "from": "alice@example.com",
                    "body": "> quoted line\n-- \nsig",
                    "already_processed": False,
                    "security_status": "verified",
                },
                {
                    "id": "em-ooo-1",
                    "from": "alice@example.com",
                    "body": "Out of office until Monday",
                    "headers": {"Auto-Submitted": "auto-replied"},
                    "already_processed": False,
                    "security_status": "verified",
                },
            ],
        }

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(dispatcher, "send_deterministic_email") as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            acted = run_user_tick("alice")

        self.assertTrue(acted)
        mock_agent.assert_not_called()
        mock_send.assert_not_called()
        processed = get_processed_email_ids("alice", db_path=self.db_path)
        self.assertIn("em-empty-1", processed)
        self.assertIn("em-ooo-1", processed)

    def test_single_pass_inbox_mixed_batch_and_untrusted_review(self) -> None:
        future_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2))
        self._complete_onboarding_with_schedules(next_run_iso=future_iso)

        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 2,
            "emails": [
                {
                    "id": "em-status-1",
                    "from": "alice@example.com",
                    "body": "STATUS",
                    "already_processed": False,
                    "security_status": "verified",
                },
                {
                    "id": "em-q-1",
                    "from": "alice@example.com",
                    "body": "Research NVDA earnings catalysts",
                    "already_processed": False,
                    "security_status": "untrusted_review",
                },
            ],
        }

        captured_prefetched: list[dict[str, Any] | None] = []
        captured_untrusted: list[bool] = []

        orig_prefetched = dispatcher.use_prefetched_inbox
        orig_untrusted = dispatcher.use_untrusted_review

        def _spy_prefetched(payload):
            captured_prefetched.append(payload)
            return orig_prefetched(payload)

        def _spy_untrusted(active=True):
            captured_untrusted.append(bool(active))
            return orig_untrusted(active)

        fake_agent = _FakeAgentContext()

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox) as mock_fetch,
            mock.patch.object(dispatcher, "send_deterministic_email", return_value={"status": "sent"}) as mock_det,
            mock.patch.object(dispatcher, "build_agent", return_value=fake_agent) as mock_build,
            mock.patch.object(dispatcher, "use_prefetched_inbox", side_effect=_spy_prefetched),
            mock.patch.object(dispatcher, "use_untrusted_review", side_effect=_spy_untrusted),
        ):
            acted = run_user_tick("alice")

        self.assertTrue(acted)
        mock_fetch.assert_called_once()
        mock_det.assert_called_once()
        mock_build.assert_called_once()
        self.assertEqual(len(captured_prefetched), 1)
        self.assertEqual([e["id"] for e in captured_prefetched[0]["emails"]], ["em-q-1"])
        self.assertEqual(captured_untrusted, [True])
        processed = get_processed_email_ids("alice", db_path=self.db_path)
        self.assertIn("em-status-1", processed)
        self.assertIn("em-q-1", processed)

    def test_inbound_rate_limit_debounced_cooldown_and_command_bypass(self) -> None:
        future_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2))
        self._complete_onboarding_with_schedules(next_run_iso=future_iso)

        now = dt.datetime.now(dt.timezone.utc)
        for _ in range(INBOUND_HOURLY_LIMIT):
            record_rate_limit_event("alice", INBOUND_LLM_RATE_BUCKET, db_path=self.db_path, now_utc=now)

        inbox_1 = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-rl-1",
                    "from": "alice@example.com",
                    "body": "Analyze gold futures",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }
        inbox_2 = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-rl-2",
                    "from": "alice@example.com",
                    "body": "Analyze silver futures",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", side_effect=[inbox_1, inbox_2]),
            mock.patch.object(dispatcher, "send_deterministic_email", return_value={"status": "sent"}) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            self.assertTrue(run_user_tick("alice"))
            self.assertTrue(run_user_tick("alice"))

        mock_agent.assert_not_called()
        self.assertEqual(mock_send.call_count, 1)
        processed = get_processed_email_ids("alice", db_path=self.db_path)
        self.assertIn("em-rl-1", processed)
        self.assertIn("em-rl-2", processed)

        cmd_inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-help-1",
                    "from": "alice@example.com",
                    "body": "HELP",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }
        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=cmd_inbox),
            mock.patch.object(dispatcher, "send_deterministic_email", return_value={"status": "sent"}) as mock_cmd_send,
            mock.patch.object(dispatcher, "build_agent") as mock_cmd_agent,
        ):
            self.assertTrue(run_user_tick("alice"))
        mock_cmd_agent.assert_not_called()
        mock_cmd_send.assert_called_once()

    def test_daily_rate_limit_blocks_without_burning_hourly(self) -> None:
        future_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2))
        self._complete_onboarding_with_schedules(next_run_iso=future_iso)

        older = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)
        for _ in range(INBOUND_DAILY_LIMIT):
            record_rate_limit_event("alice", INBOUND_LLM_RATE_BUCKET, db_path=self.db_path, now_utc=older)

        inbox = {
            "status": "ok",
            "user_id": "alice",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-daily-1",
                    "from": "alice@example.com",
                    "body": "Check macro news",
                    "already_processed": False,
                    "security_status": "verified",
                }
            ],
        }
        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(dispatcher, "send_deterministic_email", return_value={"status": "sent"}) as mock_send,
            mock.patch.object(dispatcher, "build_agent") as mock_agent,
        ):
            self.assertTrue(run_user_tick("alice"))

        mock_agent.assert_not_called()
        mock_send.assert_called_once()


class TestLeadTimeHoldAndScheduleBackoff(TempDbTestCase):
    default_user = ("bob", "bob@example.com", "bob@agent.example.com", "UTC")

    def extra_env(self) -> dict[str, str]:
        return {
            "MARKET_AGENT_DRY_RUN": "0",
            "SCHEDULE_LEAD_TIME_SECONDS": "60",
        }

    def _setup_schedule(self, next_run_iso: str, *, failure_count: int = 0) -> None:
        def _mut(profile: dict[str, Any]) -> dict[str, Any]:
            profile["onboarding"]["completed"] = True
            profile["schedules"] = [
                {
                    "id": "morning-brief",
                    "label": "Morning Brief",
                    "enabled": True,
                    "kind": "interval",
                    "every_minutes": 60,
                    "timezone": "UTC",
                    "days": ["all"],
                    "last_run_at": None,
                    "next_run_at": next_run_iso,
                    "failure_count": failure_count,
                    "backoff_until": None,
                }
            ]
            return profile

        mutate_profile(_mut, user_id="bob", db_path=self.db_path)

    def test_lead_time_hold_interruptible_by_stop_event(self) -> None:
        early_next = format_utc_iso(dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=30))
        self._setup_schedule(early_next)

        stop_ev = threading.Event()
        timer = threading.Timer(0.05, stop_ev.set)
        timer.start()
        try:
            with mock.patch.object(dispatcher, "build_agent") as mock_agent:
                start = time.monotonic()
                acted = run_user_tick("bob", skip_inbox_poll=True, stop_event=stop_ev)
                elapsed = time.monotonic() - start
        finally:
            timer.cancel()

        self.assertFalse(acted)
        self.assertLess(elapsed, 2.0)
        mock_agent.assert_not_called()
        sched = load_profile(user_id="bob", db_path=self.db_path)["schedules"][0]
        self.assertEqual(sched["next_run_at"], early_next)

    def test_schedule_success_sets_scheduled_for_and_resets_failure(self) -> None:
        past_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5))
        self._setup_schedule(past_iso, failure_count=2)

        captured_slots: list[str | None] = []
        orig_sched_for = dispatcher.use_scheduled_for

        def _spy_sched_for(slot):
            captured_slots.append(slot)
            return orig_sched_for(slot)

        fake_agent = _FakeAgentContext()

        with (
            mock.patch.object(dispatcher, "build_agent", return_value=fake_agent),
            mock.patch.object(dispatcher, "use_scheduled_for", side_effect=_spy_sched_for),
        ):
            acted = run_user_tick("bob", skip_inbox_poll=True)

        self.assertTrue(acted)
        self.assertEqual(captured_slots, [past_iso])
        sched = load_profile(user_id="bob", db_path=self.db_path)["schedules"][0]
        self.assertEqual(sched["failure_count"], 0)
        self.assertIsNone(sched["backoff_until"])
        self.assertNotEqual(sched["next_run_at"], past_iso)

    def test_schedule_failure_records_backoff_and_reraises(self) -> None:
        past_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5))
        self._setup_schedule(past_iso, failure_count=0)

        def _boom(_prompt: str) -> str:
            raise RuntimeError("transient model failure")

        fake_agent = _FakeAgentContext(on_call=_boom)
        with mock.patch.object(dispatcher, "build_agent", return_value=fake_agent):
            with self.assertRaises(RuntimeError):
                run_user_tick("bob", skip_inbox_poll=True)

        sched = load_profile(user_id="bob", db_path=self.db_path)["schedules"][0]
        self.assertEqual(sched["failure_count"], 1)
        self.assertIsNotNone(sched["backoff_until"])


class TestMultiUserDispatcher(unittest.TestCase):
    def test_pending_webhook_poll_and_schedule_never_overwrite(self) -> None:
        first_started = threading.Event()
        release_first = threading.Event()
        calls: list[dict[str, Any]] = []
        calls_lock = threading.Lock()

        def _worker(
            uid: str,
            *,
            webhook_email_ids=None,
            skip_inbox_poll: bool = False,
            quiet_idle: bool = True,
            stop_event=None,
        ) -> bool:
            _ = (quiet_idle, stop_event)
            with calls_lock:
                call_num = len(calls) + 1
                calls.append(
                    {
                        "uid": uid,
                        "email_ids": list(webhook_email_ids) if webhook_email_ids else None,
                        "skip_inbox_poll": skip_inbox_poll,
                    }
                )
            if call_num == 1:
                first_started.set()
                release_first.wait(timeout=5)
            return True

        disp = MultiUserDispatcher(max_workers=2, worker_fn=_worker)
        try:
            self.assertTrue(disp.dispatch_user("alice", reason="schedule", skip_inbox_poll=True))
            self.assertTrue(first_started.wait(timeout=2))

            self.assertFalse(
                disp.dispatch_user("alice", reason="webhook:email.received", email_ids=["e1"], skip_inbox_poll=True)
            )
            self.assertFalse(disp.dispatch_user("alice", reason="poll", skip_inbox_poll=False))
            self.assertFalse(
                disp.dispatch_user("alice", reason="webhook:email.received", email_ids=["e2"], skip_inbox_poll=True)
            )
            self.assertFalse(disp.dispatch_user("alice", reason="schedule", skip_inbox_poll=True))

            release_first.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with calls_lock:
                    if len(calls) >= 3:
                        break
                time.sleep(0.01)
        finally:
            disp.shutdown(wait=True)

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], {"uid": "alice", "email_ids": None, "skip_inbox_poll": True})
        self.assertEqual(calls[1], {"uid": "alice", "email_ids": ["e1", "e2"], "skip_inbox_poll": True})
        self.assertEqual(calls[2], {"uid": "alice", "email_ids": None, "skip_inbox_poll": False})
        self.assertEqual(len(disp._futures), 0)

    def test_shutdown_does_not_hang_under_continuous_ingress(self) -> None:
        started = threading.Event()
        stop_ingress = threading.Event()
        seen_stop = threading.Event()

        def _worker(uid: str, *, stop_event=None, **kwargs) -> bool:
            _ = (uid, kwargs)
            started.set()
            if stop_event is not None:
                if stop_event.wait(timeout=2.0):
                    seen_stop.set()
            return False

        disp = MultiUserDispatcher(max_workers=4, worker_fn=_worker)

        def _spammer() -> None:
            idx = 0
            while not stop_ingress.is_set():
                disp.dispatch_user(f"user-{idx % 6}", reason="poll", skip_inbox_poll=False)
                idx += 1
                time.sleep(0.002)

        ingress_thread = threading.Thread(target=_spammer, daemon=True)
        ingress_thread.start()
        try:
            self.assertTrue(started.wait(timeout=2))
            t0 = time.monotonic()
            disp.shutdown(wait=True)
            elapsed = time.monotonic() - t0
        finally:
            stop_ingress.set()
            ingress_thread.join(timeout=2)

        self.assertLess(elapsed, 2.0)
        self.assertTrue(seen_stop.is_set())
        self.assertFalse(disp.dispatch_user("late-user", reason="poll"))
        self.assertEqual(len(disp._futures), 0)


class _LimitsCapturingAgentContext:
    def __init__(self, on_call=None) -> None:
        self.on_call = on_call
        self.calls: list[tuple[str, Any]] = []

    def __enter__(self) -> "_LimitsCapturingAgentContext":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False

    def __call__(self, prompt: str, *, limits: Any = None) -> str:
        self.calls.append((prompt, limits))
        if self.on_call is not None:
            return self.on_call(prompt, limits)
        return "ok"


class TestThreeTierRoutingAndFallback(TempDbTestCase):
    default_user = ("carol", "carol@example.com", "carol@agent.example.com", "UTC")

    def extra_env(self) -> dict[str, str]:
        return {
            "MARKET_AGENT_DRY_RUN": "0",
            "SCHEDULE_LEAD_TIME_SECONDS": "60",
            "MARKET_AGENT_MODEL": "google/gemini-3.5-flash-lite",
            "MARKET_AGENT_MODEL_FAST": "google/gemini-3.5-flash-lite",
            "MARKET_AGENT_MODEL_STANDARD": "google/gemini-3-flash",
            "MARKET_AGENT_MODEL_DEEP": "google/gemini-3.1-pro",
        }

    def _setup_profile(
        self,
        *,
        tickers: list[str] | None = None,
        topics: list[str] | None = None,
        schedules: list[dict[str, Any]] | None = None,
    ) -> None:
        def _mut(profile: dict[str, Any]) -> dict[str, Any]:
            profile["onboarding"]["completed"] = True
            profile["onboarding"]["intro_sent_at"] = "2026-01-01T00:00:00+00:00"
            profile["strategy"]["notes"] = "Tech & macro swing focus"
            profile["tracking"]["tickers"] = [{"symbol": s} for s in (tickers or [])]
            profile["tracking"]["topics"] = list(topics or [])
            profile["schedules"] = list(schedules or [])
            return profile

        mutate_profile(_mut, user_id="carol", db_path=self.db_path)

    def _due_schedule(
        self,
        *,
        schedule_id: str = "alert-1",
        alert_only: bool = False,
        scope: dict[str, Any] | None = None,
        alert_thresholds: dict[str, Any] | None = None,
        failure_count: int = 0,
    ) -> tuple[dict[str, Any], str]:
        past_iso = format_utc_iso(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=2))
        sched: dict[str, Any] = {
            "id": schedule_id,
            "label": "Test Schedule",
            "enabled": True,
            "kind": "interval",
            "every_minutes": 60,
            "timezone": "UTC",
            "days": ["all"],
            "last_run_at": None,
            "next_run_at": past_iso,
            "failure_count": failure_count,
            "backoff_until": None,
            "alert_only": alert_only,
        }
        if scope is not None:
            sched["scope"] = scope
        if alert_thresholds is not None:
            sched["alert_thresholds"] = alert_thresholds
        return sched, past_iso

    def test_research_package_exports_and_triage_meta_aggregation(self) -> None:
        for name in (
            "route_tick",
            "prefetch_research_bundle",
            "evaluate_alert_triggers",
            "run_map_reduce",
            "compute_synth_token_budget",
            "format_map_reduce_brief",
            "build_gemini_model",
            "build_model",
            "SUPPORTED_PROVIDERS",
            "step_down_selection",
        ):
            self.assertIn(name, research_pkg.__all__)
            self.assertTrue(hasattr(research_pkg, name))

        self.assertEqual(aggregate_triage_meta([]), {})
        mixed = aggregate_triage_meta(
            [
                {
                    "id": "e1",
                    "guard_metadata": {
                        "triage_deep_research": 0.25,
                        "triage_settings_only": 0.92,
                        "triage_multi_question": 0.1,
                    },
                },
                {
                    "id": "e2",
                    "guard_metadata": {
                        "triage_deep_research": 0.85,
                        "triage_settings_only": 0.15,
                        "triage_multi_question": 0.78,
                    },
                },
            ]
        )
        self.assertEqual(mixed["triage_deep_research"], 0.85)
        self.assertEqual(mixed["triage_multi_question"], 0.78)
        self.assertEqual(mixed["triage_settings_only"], 0.15)

        all_settings = aggregate_triage_meta(
            [
                {"id": "e1", "guard_metadata": {"triage_settings_only": 0.9}},
                {"id": "e2", "guard_metadata": {"triage_settings_only": 0.8}},
            ]
        )
        self.assertEqual(all_settings["triage_settings_only"], 0.8)

    def test_tier_0b_quiet_alert_tick_zero_llm_calls_and_marks_schedule(self) -> None:
        sched, past_iso = self._due_schedule(
            schedule_id="nvda-alert",
            alert_only=True,
            scope={"tickers": ["NVDA"]},
            alert_thresholds={"pct_change_1d": 5.0},
            failure_count=1,
        )
        self._setup_profile(tickers=["NVDA"], schedules=[sched])
        bundle = PrefetchBundle(
            prices={"NVDA": {"ticker": "NVDA", "price": 120.0, "change_1d_pct": 0.4}},
            compact_text="PRICES:\n- NVDA: $120.00 (+0.40% 1D)",
        )
        quiet_result = AlertCheckResult(triggered=False, reason="Below threshold.")

        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle) as mock_prefetch,
            mock.patch.object(dispatcher, "evaluate_alert_triggers", return_value=quiet_result) as mock_eval,
            mock.patch.object(dispatcher, "build_agent") as mock_build,
        ):
            acted = run_user_tick("carol", skip_inbox_poll=True)

        self.assertTrue(acted)
        mock_prefetch.assert_called_once()
        mock_eval.assert_called_once()
        mock_build.assert_not_called()
        updated = load_profile(user_id="carol", db_path=self.db_path)["schedules"][0]
        self.assertNotEqual(updated["next_run_at"], past_iso)
        self.assertEqual(updated["failure_count"], 0)
        self.assertIsNone(updated["backoff_until"])

    def test_tier_0b_woken_alert_reuses_prefetch_and_wakes_tier_1(self) -> None:
        sched, _ = self._due_schedule(
            schedule_id="nvda-alert",
            alert_only=True,
            scope={"tickers": ["NVDA"]},
            alert_thresholds={"pct_change_1d": 3.0},
        )
        self._setup_profile(tickers=["NVDA"], schedules=[sched])
        bundle = PrefetchBundle(
            prices={"NVDA": {"ticker": "NVDA", "price": 140.0, "change_1d_pct": 6.2}},
            compact_text="PRICES:\n- NVDA: $140.00 (+6.20% 1D)",
        )
        fired = AlertCheckResult(
            triggered=True,
            numeric_triggers=["NVDA: 1D move +6.20% >= 3.00%"],
            catalyst_triggers=["NVDA guides higher (score=0.91)"],
            reason="Triggered by numeric thresholds and news catalysts.",
        )
        fake_agent = _LimitsCapturingAgentContext()

        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle) as mock_prefetch,
            mock.patch.object(dispatcher, "evaluate_alert_triggers", return_value=fired),
            mock.patch.object(dispatcher, "build_agent", return_value=fake_agent) as mock_build,
        ):
            acted = run_user_tick("carol", skip_inbox_poll=True)

        self.assertTrue(acted)
        mock_prefetch.assert_called_once()
        mock_build.assert_called_once()
        build_kwargs = mock_build.call_args.kwargs
        self.assertEqual(build_kwargs["model_spec"], "google/gemini-3.5-flash-lite")
        self.assertEqual(build_kwargs["thinking_level"], "low")
        self.assertIn("send_email", build_kwargs["tools_override"])
        self.assertIn("get_market_snapshot", build_kwargs["tools_override"])
        self.assertEqual(len(fake_agent.calls), 1)
        prompt_sent, limits_sent = fake_agent.calls[0]
        self.assertIn("ALERT TRIGGERS FIRED:", prompt_sent)
        self.assertIn("NVDA: 1D move +6.20% >= 3.00%", prompt_sent)
        self.assertIn("NVDA guides higher (score=0.91)", prompt_sent)
        self.assertIn("PREFETCHED MARKET & NEWS CONTEXT", prompt_sent)
        self.assertEqual(limits_sent, {"turns": 4, "total_tokens": 18000, "output_tokens": 4096})

    def test_tier_1_routing_limits_model_kwargs_and_legacy_compat(self) -> None:
        sched, _ = self._due_schedule(
            schedule_id="daily-small",
            scope={"tickers": ["AAPL", "MSFT"]},
        )
        self._setup_profile(tickers=["AAPL", "MSFT"], schedules=[sched])
        bundle = PrefetchBundle(compact_text="PRICES:\n- AAPL: $210.00 (+1.10% 1D)")
        capturing_agent = _LimitsCapturingAgentContext()

        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle) as mock_prefetch,
            mock.patch.object(dispatcher, "build_agent", return_value=capturing_agent) as mock_build,
        ):
            acted = run_user_tick("carol", skip_inbox_poll=True)

        self.assertTrue(acted)
        mock_prefetch.assert_called_once()
        kwargs = mock_build.call_args.kwargs
        self.assertEqual(kwargs["model_spec"], "google/gemini-3.5-flash-lite")
        self.assertEqual(kwargs["thinking_level"], "low")
        self.assertEqual(kwargs["max_output_tokens"], 4096)
        self.assertIn("get_market_snapshot", kwargs["tools_override"])
        self.assertNotIn("web_search", kwargs["tools_override"])
        self.assertEqual(capturing_agent.calls[0][1], {"turns": 4, "total_tokens": 18000, "output_tokens": 4096})
        self.assertIn("AAPL: $210.00", capturing_agent.calls[0][0])

        sched2, _ = self._due_schedule(schedule_id="daily-legacy", scope={"tickers": ["AAPL"]})
        self._setup_profile(tickers=["AAPL"], schedules=[sched2])
        legacy_agent = _FakeAgentContext()
        legacy_calls: list[dict[str, Any]] = []

        def _legacy_build(session_id: str | None = None, *, use_session: bool = False):
            legacy_calls.append({"session_id": session_id, "use_session": use_session})
            return legacy_agent

        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
            mock.patch.object(dispatcher, "build_agent", _legacy_build),
        ):
            acted_legacy = run_user_tick("carol", skip_inbox_poll=True)

        self.assertTrue(acted_legacy)
        self.assertEqual(len(legacy_calls), 1)
        self.assertEqual(len(legacy_agent.prompts), 1)

    def test_tier_2_routing_map_reduce_synth_budget_and_hook_caps(self) -> None:
        many_tickers = [f"T{i}" for i in range(10)]
        sched, _ = self._due_schedule(
            schedule_id="deep-brief",
            scope={"tickers": many_tickers, "instructions": "Compare earnings and macro risks"},
        )
        self._setup_profile(tickers=many_tickers, schedules=[sched])
        bundle = PrefetchBundle(compact_text="PRICES:\n- T0: $100.00 (+2.00% 1D)")
        mr_result = MapReduceResult(
            digests=[
                SpecialistDigest(
                    bucket="equities_metals",
                    summary="T0 led sector gains on strong guidance.",
                    key_moves=["T0 +2.0%"],
                    grounded=True,
                )
            ],
            worker_tokens=14000,
        )
        capturing_agent = _LimitsCapturingAgentContext()

        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle) as mock_prefetch,
            mock.patch.object(dispatcher, "run_map_reduce", return_value=mr_result) as mock_mr,
            mock.patch.object(dispatcher, "build_agent", return_value=capturing_agent) as mock_build,
        ):
            acted = run_user_tick("carol", skip_inbox_poll=True)

        self.assertTrue(acted)
        mock_prefetch.assert_called_once()
        mock_mr.assert_called_once()
        build_kwargs = mock_build.call_args.kwargs
        self.assertEqual(build_kwargs["model_spec"], "google/gemini-3.1-pro")
        self.assertEqual(build_kwargs["thinking_level"], "medium")
        self.assertEqual(build_kwargs["max_output_tokens"], 8192)
        self.assertIn("web_search", build_kwargs["tools_override"])
        hook = build_kwargs["budget_hook"]
        self.assertIsInstance(hook, ExecutionBudgetHook)
        self.assertEqual(hook.max_web_search_calls, 3)
        self.assertEqual(hook.max_send_email_successes, 1)
        self.assertEqual(hook.max_model_calls, 18)
        prompt_sent, limits_sent = capturing_agent.calls[0]
        self.assertIn("SPECIALIST RESEARCH BRIEF", prompt_sent)
        self.assertIn("T0 led sector gains on strong guidance.", prompt_sent)
        self.assertEqual(limits_sent, {"turns": 18, "total_tokens": 34000, "output_tokens": 8192})

        sched_floor, _ = self._due_schedule(schedule_id="deep-floor", scope={"tickers": many_tickers})
        self._setup_profile(tickers=many_tickers, schedules=[sched_floor])
        heavy_mr = MapReduceResult(digests=mr_result.digests, worker_tokens=42000)
        floor_agent = _LimitsCapturingAgentContext()
        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
            mock.patch.object(dispatcher, "run_map_reduce", return_value=heavy_mr),
            mock.patch.object(dispatcher, "build_agent", return_value=floor_agent),
        ):
            self.assertTrue(run_user_tick("carol", skip_inbox_poll=True))
        self.assertEqual(floor_agent.calls[0][1]["total_tokens"], 12000)

    def test_untrusted_tick_pinned_to_tier_1_fast_low_no_web_search(self) -> None:
        many_tickers = [f"U{i}" for i in range(10)]
        self._setup_profile(tickers=many_tickers)
        inbox = {
            "status": "ok",
            "user_id": "carol",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-untrusted-deep",
                    "from": "carol@example.com",
                    "body": "Run deep macro synthesis on all 10 tickers",
                    "already_processed": False,
                    "security_status": "untrusted_review",
                    "guard_metadata": {
                        "triage_deep_research": 0.95,
                        "triage_settings_only": 0.0,
                        "triage_multi_question": 0.9,
                    },
                }
            ],
        }
        bundle = PrefetchBundle(compact_text="PRICES:\n- U0: $50.00")
        capturing_agent = _LimitsCapturingAgentContext()

        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=inbox),
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
            mock.patch.object(dispatcher, "run_map_reduce") as mock_mr,
            mock.patch.object(dispatcher, "build_agent", return_value=capturing_agent) as mock_build,
        ):
            acted = run_user_tick("carol")

        self.assertTrue(acted)
        mock_mr.assert_not_called()
        build_kwargs = mock_build.call_args.kwargs
        self.assertEqual(build_kwargs["model_spec"], "google/gemini-3.5-flash-lite")
        self.assertEqual(build_kwargs["thinking_level"], "low")
        self.assertNotIn("web_search", build_kwargs["tools_override"])
        self.assertEqual(build_kwargs["budget_hook"].max_web_search_calls, 0)
        self.assertEqual(capturing_agent.calls[0][1], {"turns": 4, "total_tokens": 18000, "output_tokens": 4096})

    def test_fallback_step_down_on_throttled_and_api_429_with_low_thinking(self) -> None:
        many_tickers = [f"F{i}" for i in range(10)]
        bundle = PrefetchBundle(compact_text="PRICES:\n- F0: $80.00")
        mr_result = MapReduceResult(
            digests=[SpecialistDigest(bucket="equities_metals", summary="F0 stable.", grounded=True)],
            worker_tokens=6000,
        )

        for err_label, exc in (
            ("throttled", ModelThrottledException("rate limited")),
            ("api_429", genai_errors.APIError(429, {"error": {"message": "quota exceeded"}})),
        ):
            with self.subTest(error=err_label):
                sched, _ = self._due_schedule(
                    schedule_id=f"deep-{err_label}",
                    scope={"tickers": many_tickers},
                )
                self._setup_profile(tickers=many_tickers, schedules=[sched])
                build_records: list[dict[str, Any]] = []
                attempts = {"count": 0}

                def _flaky_call(_prompt: str, _limits: Any) -> str:
                    attempts["count"] += 1
                    if attempts["count"] == 1:
                        raise exc
                    return "ok"

                def _build_spy(**kwargs: Any) -> _LimitsCapturingAgentContext:
                    build_records.append(dict(kwargs))
                    return _LimitsCapturingAgentContext(on_call=_flaky_call)

                with (
                    mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
                    mock.patch.object(dispatcher, "run_map_reduce", return_value=mr_result),
                    mock.patch.object(dispatcher, "build_agent", side_effect=_build_spy),
                ):
                    acted = run_user_tick("carol", skip_inbox_poll=True)

                self.assertTrue(acted)
                self.assertEqual(len(build_records), 2)
                self.assertEqual(build_records[0]["model_spec"], "google/gemini-3.1-pro")
                self.assertEqual(build_records[0]["thinking_level"], "medium")
                self.assertEqual(build_records[1]["model_spec"], "google/gemini-3-flash")
                self.assertEqual(build_records[1]["thinking_level"], "low")

        sched_bad, _ = self._due_schedule(schedule_id="deep-400", scope={"tickers": many_tickers})
        self._setup_profile(tickers=many_tickers, schedules=[sched_bad])
        non_retryable = genai_errors.APIError(400, {"error": {"message": "bad request"}})
        bad_agent = _LimitsCapturingAgentContext(on_call=lambda _p, _l: (_ for _ in ()).throw(non_retryable))
        with (
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
            mock.patch.object(dispatcher, "run_map_reduce", return_value=mr_result),
            mock.patch.object(dispatcher, "build_agent", return_value=bad_agent) as mock_bad_build,
        ):
            with self.assertRaises(genai_errors.APIError):
                run_user_tick("carol", skip_inbox_poll=True)
        mock_bad_build.assert_called_once()
        sched_after = load_profile(user_id="carol", db_path=self.db_path)["schedules"][0]
        self.assertEqual(sched_after["failure_count"], 1)

    def test_triage_meta_routes_settings_only_and_deep_research_emails(self) -> None:
        self._setup_profile(tickers=["AAPL", "MSFT"])
        settings_inbox = {
            "status": "ok",
            "user_id": "carol",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-settings-1",
                    "from": "carol@example.com",
                    "body": "Add GOOG to my watchlist",
                    "already_processed": False,
                    "security_status": "verified",
                    "guard_metadata": {
                        "triage_deep_research": 0.05,
                        "triage_settings_only": 0.92,
                        "triage_multi_question": 0.1,
                    },
                }
            ],
        }
        settings_agent = _LimitsCapturingAgentContext()
        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=settings_inbox),
            mock.patch.object(dispatcher, "prefetch_research_bundle") as mock_prefetch,
            mock.patch.object(dispatcher, "build_agent", return_value=settings_agent) as mock_build,
        ):
            self.assertTrue(run_user_tick("carol"))
        mock_prefetch.assert_not_called()
        settings_kwargs = mock_build.call_args.kwargs
        self.assertEqual(settings_kwargs["model_spec"], "google/gemini-3.5-flash-lite")
        self.assertEqual(settings_kwargs["max_output_tokens"], 2048)
        self.assertNotIn("get_market_snapshot", settings_kwargs["tools_override"])
        self.assertNotIn("web_search", settings_kwargs["tools_override"])

        deep_inbox = {
            "status": "ok",
            "user_id": "carol",
            "unread_count": 1,
            "emails": [
                {
                    "id": "em-deep-1",
                    "from": "carol@example.com",
                    "body": "Deep dive on AAPL vs MSFT AI capex and valuation",
                    "already_processed": False,
                    "security_status": "verified",
                    "guard_metadata": {
                        "triage_deep_research": 0.88,
                        "triage_settings_only": 0.02,
                        "triage_multi_question": 0.82,
                    },
                }
            ],
        }
        bundle = PrefetchBundle(compact_text="PRICES:\n- AAPL: $210.00")
        mr_result = MapReduceResult(
            digests=[SpecialistDigest(bucket="equities_metals", summary="Capex comparison.", grounded=True)],
            worker_tokens=8000,
        )
        deep_agent = _LimitsCapturingAgentContext()
        with (
            mock.patch.object(dispatcher, "fetch_and_screen_inbox", return_value=deep_inbox),
            mock.patch.object(dispatcher, "prefetch_research_bundle", return_value=bundle),
            mock.patch.object(dispatcher, "run_map_reduce", return_value=mr_result) as mock_mr,
            mock.patch.object(dispatcher, "build_agent", return_value=deep_agent) as mock_build_deep,
        ):
            self.assertTrue(run_user_tick("carol"))
        mock_mr.assert_called_once()
        deep_kwargs = mock_build_deep.call_args.kwargs
        self.assertEqual(deep_kwargs["model_spec"], "google/gemini-3.1-pro")
        self.assertEqual(deep_kwargs["thinking_level"], "high")
        self.assertEqual(deep_kwargs["max_output_tokens"], 8192)
        self.assertEqual(deep_agent.calls[0][1], {"turns": 18, "total_tokens": 40000, "output_tokens": 8192})


if __name__ == "__main__":
    unittest.main()
