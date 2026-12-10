from __future__ import annotations

import datetime as dt
import os
import sys
import types
import unittest
from unittest.mock import patch

from market_agent.core import (
    ALL_DAY_NUMS,
    AUTO_REPLY_LOCAL_PARTS,
    AUTO_REPLY_PRECEDENCE_VALUES,
    CANONICAL_DAYS,
    DEFAULT_SCHEDULE_LEAD_TIME_SECONDS,
    DEFAULT_USER_ID,
    INBOUND_BODY_MAX_CHARS,
    MARKET_DAY_NUMS,
    MAX_CRYPTO,
    MAX_CRYPTO_IDS,
    MAX_DAILY_TIMES,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_FETCH_BYTES,
    MAX_METALS,
    MAX_NEWS_FEEDS,
    MAX_SCHEDULES,
    MAX_SCHEDULES_PER_USER,
    MAX_SPOT_METALS,
    MAX_THREAD_REFERENCES,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
    MAX_WEBHOOK_BODY_BYTES,
    MIN_INTERVAL_MINUTES,
    QUICK_COMMANDS,
    SCHEDULE_BACKOFF_MINUTES,
    SEARCH_CONTENT_MAX_CHARS,
    SPOT_METAL_CODES,
    build_reply_headers,
    extract_email_address,
    extract_header_values,
    format_utc_iso,
    get_min_interval_minutes,
    get_schedule_lead_time_seconds,
    has_failed_email_auth,
    is_auto_reply_headers,
    is_auto_reply_message,
    normalize_days,
    normalize_headers,
    normalize_references,
    parse_hhmm,
    parse_utc_iso,
    parse_utc_iso_strict,
    resolve_facade_attr,
    resolve_timezone,
    sanitize_header_id,
    sanitize_subject,
    strip_reply_prefix,
    utc_now,
    utc_now_iso,
)


class TestResolveFacadeAttrAndConstants(unittest.TestCase):
    def test_resolve_facade_attr_loaded_missing_none_and_unloaded(self) -> None:
        mod_name = "market_agent._fake_facade_test_mod"
        sentinel = object()
        self.assertIs(resolve_facade_attr(mod_name, "fn", sentinel), sentinel)
        self.assertNotIn(mod_name, sys.modules)

        fake_mod = types.ModuleType(mod_name)
        fake_mod.fn = "patched_value"
        fake_mod.nullable = None
        with patch.dict(sys.modules, {mod_name: fake_mod}):
            self.assertEqual(resolve_facade_attr(mod_name, "fn", sentinel), "patched_value")
            self.assertIsNone(resolve_facade_attr(mod_name, "nullable", sentinel))
            self.assertIs(resolve_facade_attr(mod_name, "absent", sentinel), sentinel)

    def test_shared_constants_values_and_aliases(self) -> None:
        self.assertEqual(DEFAULT_USER_ID, "default")
        self.assertEqual(MAX_TICKERS, 25)
        self.assertEqual(MAX_CRYPTO, 15)
        self.assertEqual(MAX_CRYPTO_IDS, MAX_CRYPTO)
        self.assertEqual(MAX_METALS, 5)
        self.assertEqual(MAX_SPOT_METALS, MAX_METALS)
        self.assertEqual(MAX_TOPICS, 15)
        self.assertEqual(MAX_FEEDS, 5)
        self.assertEqual(MAX_NEWS_FEEDS, MAX_FEEDS)
        self.assertEqual(MAX_FEEDBACK_RULES, 15)
        self.assertEqual(MAX_SCHEDULES, 8)
        self.assertEqual(MAX_SCHEDULES_PER_USER, MAX_SCHEDULES)
        self.assertEqual(MAX_DAILY_TIMES, 4)
        self.assertEqual(MIN_INTERVAL_MINUTES, 30)
        self.assertEqual(MAX_URL_LENGTH, 500)
        self.assertEqual(MAX_THREAD_REFERENCES, 20)
        self.assertEqual(MAX_WEBHOOK_BODY_BYTES, 262_144)
        self.assertEqual(MAX_FETCH_BYTES, 1_048_576)
        self.assertEqual(INBOUND_BODY_MAX_CHARS, 8000)
        self.assertEqual(SEARCH_CONTENT_MAX_CHARS, 800)
        self.assertEqual(DEFAULT_SCHEDULE_LEAD_TIME_SECONDS, 60)
        self.assertEqual(SCHEDULE_BACKOFF_MINUTES, (5, 15, 60, 240, 360))
        self.assertEqual(SPOT_METAL_CODES, frozenset({"XAU", "XAG", "XPT", "XPD", "HG"}))
        self.assertEqual(CANONICAL_DAYS, ("mon", "tue", "wed", "thu", "fri", "sat", "sun"))
        self.assertEqual(MARKET_DAY_NUMS, frozenset({0, 1, 2, 3, 4}))
        self.assertEqual(ALL_DAY_NUMS, frozenset({0, 1, 2, 3, 4, 5, 6}))
        self.assertIn("auto-reply", AUTO_REPLY_PRECEDENCE_VALUES)
        self.assertIn("mailer-daemon", AUTO_REPLY_LOCAL_PARTS)
        self.assertEqual(QUICK_COMMANDS, ("PAUSE", "RESUME", "STATUS", "SCHEDULES", "HELP"))


class TestTimeUtils(unittest.TestCase):
    def test_utc_now_format_and_parse(self) -> None:
        now = utc_now()
        self.assertEqual(now.tzinfo, dt.timezone.utc)

        naive = dt.datetime(2026, 12, 7, 10, 30, 15)
        self.assertEqual(utc_now(naive), dt.datetime(2026, 12, 7, 10, 30, 15, tzinfo=dt.timezone.utc))

        ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
        aware = dt.datetime(2026, 12, 7, 15, 0, 0, 123456, tzinfo=ist)
        self.assertEqual(format_utc_iso(aware), "2026-12-07T09:30:00+00:00")
        self.assertEqual(utc_now_iso(aware, timespec="microseconds"), "2026-12-07T09:30:00.123456+00:00")

        self.assertEqual(
            parse_utc_iso("2026-12-07T09:30:00Z"),
            dt.datetime(2026, 12, 7, 9, 30, 0, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(
            parse_utc_iso("2026-12-07T09:30:00"),
            dt.datetime(2026, 12, 7, 9, 30, 0, tzinfo=dt.timezone.utc),
        )
        self.assertIsNone(parse_utc_iso(None))
        self.assertIsNone(parse_utc_iso("   "))

        with self.assertRaises(ValueError):
            parse_utc_iso_strict("")
        with self.assertRaises(ValueError):
            parse_utc_iso_strict("not-a-timestamp")

    def test_resolve_timezone_and_parse_hhmm(self) -> None:
        name, tz = resolve_timezone("Asia/Kolkata")
        self.assertEqual(name, "Asia/Kolkata")
        self.assertEqual(str(tz), "Asia/Kolkata")

        fb_name, _ = resolve_timezone("  ", fallback="America/New_York")
        self.assertEqual(fb_name, "America/New_York")

        with self.assertRaises(ValueError):
            resolve_timezone("Mars/Olympus")

        self.assertEqual(parse_hhmm("9:05"), (9, 5))
        self.assertEqual(parse_hhmm("23:59"), (23, 59))
        for bad in ("24:00", "12:60", "0900", ""):
            with self.assertRaises(ValueError):
                parse_hhmm(bad)

    def test_normalize_days(self) -> None:
        self.assertEqual(normalize_days(None), ["all"])
        self.assertEqual(normalize_days("daily"), ["all"])
        self.assertEqual(normalize_days("weekdays"), ["market_days"])
        self.assertEqual(normalize_days(["mon", "tue", "wed", "thu", "fri"]), ["market_days"])
        self.assertEqual(normalize_days(["weekdays", "weekend"]), ["all"])
        self.assertEqual(normalize_days("fri, mon, thurs"), ["mon", "thu", "fri"])
        with self.assertRaises(ValueError):
            normalize_days(["funday"])

    def test_env_schedule_helpers(self) -> None:
        with patch.dict(os.environ, {"SCHEDULE_LEAD_TIME_SECONDS": "", "MIN_SCHEDULE_INTERVAL_MINUTES": ""}):
            self.assertEqual(get_schedule_lead_time_seconds(), 60)
            self.assertEqual(get_min_interval_minutes(), 30)

        with patch.dict(os.environ, {"SCHEDULE_LEAD_TIME_SECONDS": "120", "MIN_SCHEDULE_INTERVAL_MINUTES": "15"}):
            self.assertEqual(get_schedule_lead_time_seconds(), 120)
            self.assertEqual(get_min_interval_minutes(), 15)

        with patch.dict(os.environ, {"SCHEDULE_LEAD_TIME_SECONDS": "-5", "MIN_SCHEDULE_INTERVAL_MINUTES": "0"}):
            self.assertEqual(get_schedule_lead_time_seconds(), 0)
            self.assertEqual(get_min_interval_minutes(), 1)

        with patch.dict(os.environ, {"SCHEDULE_LEAD_TIME_SECONDS": "abc", "MIN_SCHEDULE_INTERVAL_MINUTES": "xyz"}):
            self.assertEqual(get_schedule_lead_time_seconds(), 60)
            self.assertEqual(get_min_interval_minutes(), 30)


class TestMailHeaders(unittest.TestCase):
    def test_extract_email_address_and_subject_helpers(self) -> None:
        self.assertEqual(extract_email_address("Alice <ALICE@Example.COM>"), "alice@example.com")
        self.assertEqual(extract_email_address("bob@example.com"), "bob@example.com")
        self.assertEqual(extract_email_address("a@b.com, c@d.com"), "")
        self.assertEqual(extract_email_address("a@b.com\r\nBcc: x@y.com"), "")
        self.assertEqual(extract_email_address("@example.com"), "")

        self.assertEqual(sanitize_subject("  Hello\r\nWorld\x07!  "), "Hello World!")
        self.assertEqual(len(sanitize_subject("x" * 200)), 160)
        self.assertEqual(strip_reply_prefix("Re: Fwd: Re: Gold Update"), "Gold Update")
        self.assertEqual(sanitize_header_id(" <m1@example.com>\r\n "), "<m1@example.com>")

    def test_normalize_references_and_build_reply_headers(self) -> None:
        raw_refs = [f"<m{i}@example.com>" for i in range(1, 26)]
        capped = normalize_references("<root@example.com>", raw_refs)
        self.assertEqual(len(capped), MAX_THREAD_REFERENCES)
        self.assertEqual(capped[0], "<root@example.com>")
        self.assertEqual(capped[-1], "<m25@example.com>")

        subj, hdrs = build_reply_headers(
            {
                "subject": "Re: Market Brief",
                "root_message_id": "<root@example.com>",
                "last_message_id": "<last@example.com>",
                "references": ["<mid@example.com>"],
            },
            fallback_subject="Ignored",
        )
        self.assertEqual(subj, "Re: Market Brief")
        self.assertEqual(hdrs["In-Reply-To"], "<last@example.com>")
        self.assertEqual(hdrs["References"], "<root@example.com> <mid@example.com> <last@example.com>")

        fb_subj, empty_hdrs = build_reply_headers(None, fallback_subject="Initial Brief")
        self.assertEqual(fb_subj, "Initial Brief")
        self.assertEqual(empty_hdrs, {})

    def test_normalize_headers_dict_list_and_extract(self) -> None:
        from_dict = normalize_headers(
            {
                "Auto-Submitted": " auto-replied ",
                "X-Multi": ["a", None, 42],
                "": "skip",
                123: "skip",
                "X-None": None,
            }
        )
        self.assertEqual(from_dict, {"auto-submitted": ["auto-replied"], "x-multi": ["a", "42"]})

        from_list = normalize_headers(
            [
                {"name": "Received-SPF", "value": "pass"},
                {"name": "received-spf", "value": ("softfail", None)},
                {"name": "Skip", "value": None},
                "invalid-entry",
            ]
        )
        self.assertEqual(from_list, {"received-spf": ["pass", "softfail"]})
        self.assertEqual(extract_header_values(from_list, "RECEIVED-SPF"), ["pass", "softfail"])
        self.assertEqual(extract_header_values(None, "x-test"), [])

    def test_auto_reply_detection_edge_cases(self) -> None:
        env = {"EMAIL_FROM": "Agent <agent@example.com>", "EMAIL_REPLY_TO": "reply@example.com"}
        with patch.dict(os.environ, env, clear=False):
            self.assertTrue(is_auto_reply_headers({"Auto-Submitted": "auto-replied"}, sender="alice@example.com"))
            self.assertFalse(is_auto_reply_headers({"Auto-Submitted": "no"}, sender="alice@example.com"))
            self.assertTrue(is_auto_reply_headers({"Precedence": "auto-reply"}, sender="alice@example.com"))
            self.assertTrue(is_auto_reply_headers({"X-Auto-Response-Suppress": "OOF"}, sender="alice@example.com"))
            self.assertFalse(is_auto_reply_headers({"X-Auto-Response-Suppress": "None"}, sender="alice@example.com"))
            self.assertTrue(is_auto_reply_headers({"Return-Path": " <> "}, sender="alice@example.com"))
            self.assertTrue(
                is_auto_reply_headers([{"name": "From", "value": "MAILER-DAEMON@mx.example.com"}], sender="")
            )
            self.assertTrue(is_auto_reply_headers(None, sender="postmaster@example.com"))
            self.assertTrue(is_auto_reply_headers(None, sender="Agent <agent@example.com>"))
            self.assertTrue(is_auto_reply_headers(None, sender="reply@example.com"))
            self.assertFalse(is_auto_reply_headers(None, sender="alice@example.com"))
            self.assertTrue(
                is_auto_reply_message({"from": "alice@example.com", "headers": {"Precedence": "bulk"}})
            )
            self.assertTrue(
                is_auto_reply_headers(None, sender="custom@example.com", self_addresses=["custom@example.com"])
            )

    def test_has_failed_email_auth(self) -> None:
        self.assertTrue(has_failed_email_auth({"spf": "fail"}))
        self.assertTrue(has_failed_email_auth({"auth": {"dkim": "softfail"}}))
        self.assertTrue(has_failed_email_auth({"authentication": {"dmarc": {"result": "FAIL"}}}))
        self.assertTrue(has_failed_email_auth({"authentication_results": "mx.test; dkim=fail"}))
        self.assertTrue(
            has_failed_email_auth({"headers": [{"name": "Authentication-Results", "value": "dmarc=softfail"}]})
        )
        self.assertTrue(has_failed_email_auth({"headers": {"Received-SPF": "softfail (domain)"}}))
        self.assertFalse(
            has_failed_email_auth(
                {
                    "spf": "pass",
                    "auth": {"dkim": {"status": "pass"}},
                    "headers": {"Authentication-Results": "mx.test; spf=pass dkim=pass dmarc=pass"},
                }
            )
        )


if __name__ == "__main__":
    unittest.main()
