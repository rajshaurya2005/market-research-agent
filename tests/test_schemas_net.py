from __future__ import annotations

import copy
import dataclasses
import math
import socket
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from market_agent.config_store import EMPTY_PROFILE
from market_agent.net_safety import (
    ResponseTooLargeError,
    UnsafeURLError,
    safe_fetch_bytes,
    sanitize_result_url,
    validate_public_https_url,
    validate_spot_metal_code,
)
from market_agent.schemas import (
    INBOUND_BODY_MAX_CHARS,
    MAX_CRYPTO,
    MAX_CRYPTO_IDS,
    MAX_DAILY_TIMES,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_ITEMS_PER_SOURCE,
    MAX_METALS,
    MAX_NEWS_FEEDS,
    MAX_SCHEDULES,
    MAX_SCHEDULES_PER_USER,
    MAX_SPOT_METALS,
    MAX_TICKERS,
    MAX_TOPICS,
    MAX_URL_LENGTH,
    MIN_INTERVAL_MINUTES,
    SEARCH_CONTENT_MAX_CHARS,
    AlertCheckResult,
    AlertThresholds,
    CryptoPulseInput,
    MapReduceResult,
    MarketSnapshotInput,
    ModelSelection,
    NewsFeedEntry,
    OutboundEmailContent,
    OutboundLink,
    OutboundMetricRow,
    OutboundSection,
    PrefetchBundle,
    ProfileUpdatePatch,
    RemoveProfileItemInput,
    ResendWebhookEvent,
    RouteDecision,
    ScheduleRecord,
    ScheduleScope,
    ScheduleUpsertInput,
    SpecialistDigest,
    TickerEntry,
    TickerNewsInput,
    TopicNewsInput,
    UserProfile,
    WebSearchInput,
)
from market_agent.storage.migrations import init_db
from market_agent.storage.schedule_codec import _schedule_row_to_dict, _upsert_schedule_row


def _fake_addrinfo(ips: list[str], port: int = 443) -> list[tuple[Any, ...]]:
    results = []
    for ip in ips:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
        results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return results


class _FakeStreamResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        chunks: list[bytes] | None = None,
        url: str = "https://example.com/",
    ) -> None:
        self.status_code = status_code
        self.headers = dict(headers or {})
        self._chunks = chunks if chunks is not None else [b"ok"]
        self._url = url
        self.chunks_yielded = 0

    def __enter__(self) -> _FakeStreamResponse:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("GET", self._url)
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError("HTTP error", request=req, response=resp)

    def iter_bytes(self):
        for chunk in self._chunks:
            self.chunks_yielded += 1
            yield chunk


class _FakeClient:
    def __init__(self, responses: list[_FakeStreamResponse], recorded_urls: list[str]) -> None:
        self._responses = list(responses)
        self._recorded_urls = recorded_urls

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def stream(self, method: str, url: str) -> _FakeStreamResponse:
        assert method == "GET"
        self._recorded_urls.append(url)
        return self._responses.pop(0)


class TestPyprojectDependencies(unittest.TestCase):
    def test_required_dependencies_declared(self) -> None:
        pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
        data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
        deps = data["project"]["dependencies"]
        self.assertIn("pydantic>=2.10", deps)
        self.assertIn("requests>=2.32", deps)


class TestNetSafety(unittest.TestCase):
    def test_validate_spot_metal_code(self) -> None:
        for code, expected in [
            ("XAU", "XAU"),
            (" xag ", "XAG"),
            ("xpt", "XPT"),
            ("XPD", "XPD"),
            ("hg", "HG"),
        ]:
            self.assertEqual(validate_spot_metal_code(code), expected)

        for bad in ["", "BTC", "GOLD", "../XAU", "XAU/foo", "XAU?a=1", 123]:
            with self.assertRaises(ValueError):
                validate_spot_metal_code(bad)

    def test_validate_public_https_url_accepts_public_host(self) -> None:
        with patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])):
            cleaned = validate_public_https_url("  https://feeds.example.com/rss.xml  ")
        self.assertEqual(cleaned, "https://feeds.example.com/rss.xml")

        with patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"], 80)):
            cleaned_http = validate_public_https_url("http://example.com/news", allow_http=True)
        self.assertEqual(cleaned_http, "http://example.com/news")

    def test_validate_public_https_url_rejects_schemes_creds_length_control_chars(self) -> None:
        bad_urls = [
            "",
            "   ",
            "http://example.com/feed",
            "ftp://example.com/feed",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "data:text/html,hi",
            "https://user:pass@example.com/feed",
            "https://@example.com/feed",
            "https://evil.com\\@127.0.0.1/",
            "https://example.com/feed\r\n",
            "\nhttps://example.com/feed",
            "https://example.com/\x00feed",
            "https://example.com/feed\t",
            "https://example.com/has space",
            "https://example.com:99999/feed",
            "https://example.com:0/feed",
            "https://[fe80::1%25eth0]/",
            "https://example.com../feed",
            "https://example.com/" + "a" * 500,
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(UnsafeURLError):
                    validate_public_https_url(bad, resolve_dns=False)

    def test_validate_public_https_url_rejects_local_and_noncanonical_hosts(self) -> None:
        bad_hosts = [
            "https://localhost/api",
            "https://localhost./api",
            "https://sub.localhost/api",
            "https://printer.local/api",
            "https://metadata.google.internal/computeMetadata/v1/",
            "https://metadata/v1",
            "https://a.localhost.localdomain/",
            "https://127.1/",
            "https://0177.0.0.1/",
            "https://0x7f000001/",
            "https://0x7f.0.0.1/",
            "https://2130706433/",
        ]
        for bad in bad_hosts:
            with self.subTest(url=bad):
                with self.assertRaises(UnsafeURLError):
                    validate_public_https_url(bad, resolve_dns=False)

    def test_validate_public_https_url_rejects_disallowed_ip_literals_and_dns(self) -> None:
        disallowed_ips = [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "224.0.0.1",
            "0.0.0.0",
            "240.0.0.1",
            "::1",
            "fe80::1",
            "fc00::1",
            "ff02::1",
            "::",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "64:ff9b::7f00:1",
            "2002:7f00:0001::1",
        ]
        for ip in disallowed_ips:
            literal_host = f"[{ip}]" if ":" in ip else ip
            with self.subTest(ip=ip, mode="literal"):
                with self.assertRaises(UnsafeURLError):
                    validate_public_https_url(f"https://{literal_host}/", resolve_dns=False)
            with self.subTest(ip=ip, mode="dns"):
                with patch(
                    "market_agent.net_safety.socket.getaddrinfo",
                    return_value=_fake_addrinfo(["93.184.216.34", ip]),
                ):
                    with self.assertRaises(UnsafeURLError):
                        validate_public_https_url("https://rebind.example.com/", resolve_dns=True)

        with patch(
            "market_agent.net_safety.socket.getaddrinfo",
            side_effect=socket.gaierror("DNS failed"),
        ):
            with self.assertRaises(UnsafeURLError):
                validate_public_https_url("https://nxdomain.example.com/", resolve_dns=True)

    def test_sanitize_result_url_drops_instead_of_slicing(self) -> None:
        exact_500 = "https://example.com/" + ("a" * (500 - len("https://example.com/")))
        self.assertEqual(len(exact_500), 500)
        self.assertEqual(sanitize_result_url(exact_500), exact_500)

        over_500 = exact_500 + "b"
        self.assertEqual(len(over_500), 501)
        self.assertIsNone(sanitize_result_url(over_500))

        self.assertEqual(sanitize_result_url("http://news.example.com/story"), "http://news.example.com/story")
        self.assertIsNone(sanitize_result_url("javascript:alert(1)"))
        self.assertIsNone(sanitize_result_url("https://169.254.169.254/latest/meta-data/"))
        self.assertIsNone(sanitize_result_url("https://user:pw@example.com/a"))
        self.assertIsNone(sanitize_result_url(None))

    def test_safe_fetch_bytes_success_and_valid_redirect(self) -> None:
        recorded: list[str] = []
        responses = [
            _FakeStreamResponse(status_code=302, headers={"location": "/final.xml"}),
            _FakeStreamResponse(status_code=200, chunks=[b"<rss>", b"</rss>"]),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses, recorded)),
        ):
            data, final_url = safe_fetch_bytes("https://feeds.example.com/start")
        self.assertEqual(data, b"<rss></rss>")
        self.assertEqual(final_url, "https://feeds.example.com/final.xml")
        self.assertEqual(
            recorded,
            ["https://feeds.example.com/start", "https://feeds.example.com/final.xml"],
        )

    def test_safe_fetch_bytes_blocks_ssrf_redirect_and_downgrade(self) -> None:
        recorded: list[str] = []
        responses = [
            _FakeStreamResponse(status_code=302, headers={"location": "https://169.254.169.254/latest/meta-data/"}),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses, recorded)),
        ):
            with self.assertRaises(UnsafeURLError):
                safe_fetch_bytes("https://feeds.example.com/start")
        self.assertEqual(recorded, ["https://feeds.example.com/start"])

        recorded2: list[str] = []
        responses2 = [
            _FakeStreamResponse(status_code=301, headers={"location": "http://feeds.example.com/plain"}),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses2, recorded2)),
        ):
            with self.assertRaises(UnsafeURLError):
                safe_fetch_bytes("https://feeds.example.com/start", allow_http=False)
        self.assertEqual(recorded2, ["https://feeds.example.com/start"])

    def test_safe_fetch_bytes_redirect_limit_and_missing_location(self) -> None:
        recorded: list[str] = []
        responses = [
            _FakeStreamResponse(status_code=302, headers={"location": "https://feeds.example.com/hop1"}),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses, recorded)),
        ):
            with self.assertRaises(UnsafeURLError):
                safe_fetch_bytes("https://feeds.example.com/start", max_redirects=0)

        responses_missing = [_FakeStreamResponse(status_code=302, headers={})]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses_missing, [])),
        ):
            with self.assertRaises(UnsafeURLError):
                safe_fetch_bytes("https://feeds.example.com/start")

        responses_ctrl = [
            _FakeStreamResponse(status_code=302, headers={"location": "https://feeds.example.com/ok\r\nX-Inject: 1"}),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses_ctrl, [])),
        ):
            with self.assertRaises(UnsafeURLError):
                safe_fetch_bytes("https://feeds.example.com/start")

    def test_safe_fetch_bytes_enforces_size_caps(self) -> None:
        responses_cl = [
            _FakeStreamResponse(status_code=200, headers={"content-length": "2048"}, chunks=[b"x"]),
        ]
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient(responses_cl, [])),
        ):
            with self.assertRaises(ResponseTooLargeError):
                safe_fetch_bytes("https://feeds.example.com/big", max_bytes=1024)

        stream_resp = _FakeStreamResponse(
            status_code=200,
            headers={"content-length": "not-an-int"},
            chunks=[b"a" * 600, b"b" * 600, b"c" * 600],
        )
        with (
            patch("market_agent.net_safety.socket.getaddrinfo", return_value=_fake_addrinfo(["93.184.216.34"])),
            patch("market_agent.net_safety.httpx.Client", return_value=_FakeClient([stream_resp], [])),
        ):
            with self.assertRaises(ResponseTooLargeError):
                safe_fetch_bytes("https://feeds.example.com/stream", max_bytes=1000)
        self.assertEqual(stream_resp.chunks_yielded, 2)

        with self.assertRaises(ValueError):
            safe_fetch_bytes("https://feeds.example.com/a", max_bytes=True)


class TestSchemas(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual(MAX_TICKERS, 25)
        self.assertEqual(MAX_CRYPTO, 15)
        self.assertEqual(MAX_CRYPTO_IDS, 15)
        self.assertEqual(MAX_METALS, 5)
        self.assertEqual(MAX_SPOT_METALS, 5)
        self.assertEqual(MAX_TOPICS, 15)
        self.assertEqual(MAX_FEEDS, 5)
        self.assertEqual(MAX_NEWS_FEEDS, 5)
        self.assertEqual(MAX_FEEDBACK_RULES, 15)
        self.assertEqual(MAX_ITEMS_PER_SOURCE, 5)
        self.assertEqual(MAX_SCHEDULES, 8)
        self.assertEqual(MAX_SCHEDULES_PER_USER, 8)
        self.assertEqual(MAX_DAILY_TIMES, 4)
        self.assertEqual(MIN_INTERVAL_MINUTES, 30)
        self.assertEqual(MAX_URL_LENGTH, 500)
        self.assertEqual(SEARCH_CONTENT_MAX_CHARS, 800)
        self.assertEqual(INBOUND_BODY_MAX_CHARS, 8000)

    def test_user_profile_validates_empty_profile_and_forbids_extra(self) -> None:
        profile = UserProfile.model_validate(copy.deepcopy(EMPTY_PROFILE))
        self.assertEqual(profile.user.timezone, "UTC")
        self.assertEqual(profile.schedules, [])

        with self.assertRaises(ValidationError):
            UserProfile.model_validate({**copy.deepcopy(EMPTY_PROFILE), "unexpected": 1})

    def test_profile_update_patch_excludes_privileged_fields(self) -> None:
        patch_ok = ProfileUpdatePatch.model_validate(
            {
                "agent": {"name": "Atlas"},
                "user": {"timezone": "Asia/Kolkata"},
                "onboarding": {"completed": True, "intro_sent_at": "2026-12-07T04:00:00Z"},
                "tracking": {
                    "tickers": ["AAPL", {"symbol": "GC=F", "label": "Gold"}],
                    "crypto_ids": ["Bitcoin"],
                    "spot_metals": ["xau", "XAG"],
                    "topics": ["Federal Reserve"],
                    "news_feeds": ["https://feeds.example.com/rss", {"name": "Macro", "url": "https://macro.example.com/feed"}],
                },
                "feedback_rules": ["Keep updates under 300 words"],
            }
        )
        self.assertEqual(patch_ok.tracking.spot_metals, ["XAU", "XAG"])
        self.assertEqual(patch_ok.tracking.crypto_ids, ["bitcoin"])
        self.assertEqual(patch_ok.tracking.tickers[0], TickerEntry(symbol="AAPL"))
        self.assertEqual(patch_ok.tracking.news_feeds[0], NewsFeedEntry(name="", url="https://feeds.example.com/rss"))

        forbidden_payloads = [
            {"user": {"email": "attacker@evil.com"}},
            {"inbox": {"reply_to": "x@y.com"}},
            {"inbox": {"processed_email_ids": []}},
            {"processed_email_ids": ["e1"]},
            {"schedules": []},
            {"user": {"timezone": "Mars/Olympus"}},
            {"tracking": {"news_feeds": [{"name": "Bad", "url": "http://example.com/rss"}]}},
            {"tracking": {"news_feeds": [{"name": "Bad", "url": "https://127.0.0.1/rss"}]}},
            {"tracking": {"news_feeds": [{"name": "Bad", "url": "https://example.com/rss\r\n"}]}},
            {"tracking": {"spot_metals": ["BTC"]}},
            {"tracking": {"tickers": [f"T{i}" for i in range(MAX_TICKERS + 1)]}},
            {"tracking": {"crypto_ids": [f"coin-{i}" for i in range(MAX_CRYPTO + 1)]}},
            {"tracking": {"spot_metals": ["XAU", "XAG", "XPT", "XPD", "HG", "XAU"]}},
            {"tracking": {"topics": [f"topic {i}" for i in range(MAX_TOPICS + 1)]}},
            {"tracking": {"news_feeds": [f"https://feeds{i}.example.com/rss" for i in range(MAX_FEEDS + 1)]}},
            {"feedback_rules": [f"rule {i}" for i in range(MAX_FEEDBACK_RULES + 1)]},
        ]
        for payload in forbidden_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    ProfileUpdatePatch.model_validate(payload)

    def test_remove_profile_item_input_allowlist(self) -> None:
        item = RemoveProfileItemInput(field_path="tracking.tickers", value="AAPL")
        self.assertEqual(item.field_path, "tracking.tickers")

        for blocked in [
            "inbox.processed_email_ids",
            "processed_email_ids",
            "inbox",
            "schedules",
            "user.email",
            "inbox.thread.references",
        ]:
            with self.subTest(field_path=blocked):
                with self.assertRaises(ValidationError):
                    RemoveProfileItemInput(field_path=blocked, value="x")

        with self.assertRaises(ValidationError):
            RemoveProfileItemInput(field_path="tracking.tickers", value="AAPL", extra_key="nope")

    def test_schedule_models_validation(self) -> None:
        up = ScheduleUpsertInput(
            schedule_id="Gold-2H",
            label="Gold Check",
            kind="interval",
            every_hours=0.5,
            days="weekdays",
            timezone="America/New_York",
            window_start="9:00",
            window_end="17:00",
            spot_metals=["xau"],
        )
        self.assertEqual(up.schedule_id, "gold-2h")
        self.assertEqual(up.days, ["market_days"])
        self.assertEqual(up.window_start, "09:00")
        self.assertEqual(up.resolved_interval_minutes(), 30)
        self.assertEqual(up.spot_metals, ["XAU"])

        daily = ScheduleUpsertInput(
            schedule_id="daily-brief",
            label="Daily Brief",
            kind="daily",
            times=["16:00", "9:30"],
            days=["mon", "fri"],
        )
        self.assertEqual(daily.times, ["09:30", "16:00"])

        rec = ScheduleRecord(
            id="once-check",
            label="FOMC Alert",
            kind="once",
            run_at="2026-12-10T18:00:00Z",
            scope=ScheduleScope(tickers=["^GSPC"], spot_metals=["xag"], instructions="Check yield reaction."),
        )
        self.assertEqual(rec.scope.spot_metals, ["XAG"])

        invalid_upserts: list[dict[str, Any]] = [
            {"schedule_id": "s1", "label": "Too Fast", "kind": "interval", "every_minutes": 29},
            {"schedule_id": "s1", "label": "Too Slow", "kind": "interval", "every_minutes": 525_601},
            {"schedule_id": "s1", "label": "Too Slow Hr", "kind": "interval", "every_hours": 8761},
            {"schedule_id": "s1", "label": "Too Fast Hr", "kind": "interval", "every_hours": 0.25},
            {"schedule_id": "s1", "label": "Bool Min", "kind": "interval", "every_minutes": True},
            {"schedule_id": "s1", "label": "Too Many Times", "kind": "daily", "times": ["08:00", "10:00", "12:00", "14:00", "16:00"]},
            {"schedule_id": "s1", "label": "Dup Flood Times", "kind": "daily", "times": ["09:00"] * 100},
            {"schedule_id": "s1", "label": "Bad Time", "kind": "daily", "times": ["25:00"]},
            {"schedule_id": "s1", "label": "No Run At", "kind": "once"},
            {"schedule_id": "s1", "label": "Bad TZ", "kind": "interval", "every_minutes": 60, "timezone": "Invalid/TZ"},
            {"schedule_id": "s1", "label": "Half Window", "kind": "interval", "every_minutes": 60, "window_start": "09:00"},
            {"schedule_id": "s1", "label": "Bad Day", "kind": "interval", "every_minutes": 60, "days": ["funday"]},
            {"schedule_id": "s1", "label": "Extra", "kind": "interval", "every_minutes": 60, "bogus": 1},
        ]
        for kwargs in invalid_upserts:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    ScheduleUpsertInput(**kwargs)

    def test_tool_input_models(self) -> None:
        ws = WebSearchInput(
            query="gold ETF flows",
            max_results=10,
            topic="finance",
            time_range="",
            search_depth="advanced",
            include_domains=["reuters.com", "bloomberg.com"],
        )
        self.assertIsNone(ws.time_range)
        self.assertEqual(ws.max_results, 10)

        for bad_ws in [
            {"query": ""},
            {"query": "x" * 401},
            {"query": "ok", "max_results": 0},
            {"query": "ok", "max_results": 11},
            {"query": "ok", "max_results": True},
            {"query": "ok", "topic": "sports"},
            {"query": "ok", "search_depth": "deep"},
            {"query": "ok", "include_domains": ["localhost"]},
            {"query": "ok", "include_domains": ["127.0.0.1"]},
            {"query": "ok", "include_domains": ["93.184.216.34"]},
            {"query": "ok", "include_domains": ["example.com.."]},
            {"query": "ok", "include_domains": [f"d{i}.example.com" for i in range(11)]},
            {"query": "ok", "unknown": 1},
        ]:
            with self.subTest(bad_ws=bad_ws):
                with self.assertRaises(ValidationError):
                    WebSearchInput(**bad_ws)

        ms = MarketSnapshotInput(tickers=["NVDA", "^GSPC"], spot_metals=["xau"], period="5d")
        self.assertEqual(ms.spot_metals, ["XAU"])
        with self.assertRaises(ValidationError):
            MarketSnapshotInput(spot_metals=["INVALID"])

        tn = TopicNewsInput(topics=["gold"], max_per_source=5)
        self.assertEqual(tn.max_per_source, 5)
        with self.assertRaises(ValidationError):
            TopicNewsInput(max_per_source=6)
        with self.assertRaises(ValidationError):
            TopicNewsInput(max_per_source=True)

        tkn1 = TickerNewsInput(ticker="NVDA", max_per_source=3)
        self.assertEqual(tkn1.max_items, 3)
        self.assertEqual(tkn1.max_per_source, 3)
        tkn2 = TickerNewsInput(ticker="NVDA", max_items=4)
        self.assertEqual(tkn2.max_items, 4)
        with self.assertRaises(ValidationError):
            TickerNewsInput(ticker="NVDA", max_per_source=6)
        with self.assertRaises(ValidationError):
            TickerNewsInput(ticker="NVDA", extra=1)

        cp = CryptoPulseInput(coins=["Bitcoin"], limit=15)
        self.assertEqual(cp.coins, ["bitcoin"])
        self.assertEqual(cp.limit, 15)
        with self.assertRaises(ValidationError):
            CryptoPulseInput(limit=16)
        with self.assertRaises(ValidationError):
            CryptoPulseInput(limit=False)

    def test_resend_webhook_event_handles_string_to_without_charsplitting(self) -> None:
        ev = ResendWebhookEvent.model_validate(
            {
                "type": "email.received",
                "created_at": "2026-12-07T04:00:00Z",
                "extra_top": "ignored",
                "data": {
                    "email_id": "em_123",
                    "from": "Alice <alice@example.com>",
                    "to": "agent@inbox.example.com",
                    "received_for": "alias@inbox.example.com",
                    "headers": {"Auto-Submitted": "no"},
                    "cc": ["ignored@example.com"],
                    "attachments": [],
                },
            }
        )
        self.assertEqual(ev.data.to, ["agent@inbox.example.com"])
        self.assertEqual(ev.data.received_for, ["alias@inbox.example.com"])
        self.assertEqual(ev.all_recipients, ["agent@inbox.example.com", "alias@inbox.example.com"])
        self.assertEqual(ev.all_to_addresses(), ["agent@inbox.example.com", "alias@inbox.example.com"])
        self.assertEqual(ev.data.from_, "Alice <alice@example.com>")
        self.assertEqual(ev.data.from_address, "Alice <alice@example.com>")
        self.assertEqual(ev.data.headers, {"Auto-Submitted": "no"})

        ev_from_kw = ResendWebhookEvent.model_validate(
            {
                "type": "email.received",
                "data": {"from_": "Bob <bob@example.com>", "to": ["agent@inbox.example.com"]},
            }
        )
        self.assertEqual(ev_from_kw.data.from_, "Bob <bob@example.com>")

        with self.assertRaises(ValidationError):
            ResendWebhookEvent.model_validate({"type": "   "})

        ev_null = ResendWebhookEvent.model_validate(
            {
                "type": "email.delivered",
                "data": None,
            }
        )
        self.assertEqual(ev_null.data.email_id, "")
        self.assertEqual(ev_null.all_recipients, [])

    def test_outbound_email_content_models(self) -> None:
        content = OutboundEmailContent(
            title="Morning Market Brief",
            subtitle="Pre-market snapshot",
            summary="Gold rallied while yields eased.",
            metrics=[OutboundMetricRow(label="Gold (XAU)", value="$2,650.00", change="+1.2%")],
            sections=[OutboundSection(heading="Macro", bullets=["CPI cooled"], note="Watch Fed speakers.")],
            links=[OutboundLink(title="Reuters", url="https://www.reuters.com/markets/")],
        )
        self.assertEqual(content.metrics[0].label, "Gold (XAU)")

        with self.assertRaises(ValidationError):
            OutboundEmailContent(title="Bad", unknown_field="nope")
        with self.assertRaises(ValidationError):
            OutboundLink(title="Bad", url="javascript:alert(1)")
        with self.assertRaises(ValidationError):
            OutboundLink(title="Bad", url="https://example.com/" + "a" * 500)
        with self.assertRaises(ValidationError):
            OutboundLink(title="Bad", url="https://example.com/a\r\n")
        with self.assertRaises(ValidationError):
            OutboundMetricRow(label="A", value="1", bogus="x")
        with self.assertRaises(ValidationError):
            OutboundSection(heading="H", bullets=["ok"], bogus="x")

    def test_research_schemas_alert_thresholds_digest_and_contracts(self) -> None:
        thresholds = AlertThresholds(
            pct_change_1d=2.5,
            price_above={"nvda": 150, "gc=f": 2700.5},
            price_below={"xau": 2500},
            catalyst_threshold=0.85,
        )
        self.assertEqual(thresholds.price_above, {"NVDA": 150.0, "GC=F": 2700.5})
        self.assertEqual(thresholds.price_below, {"XAU": 2500.0})
        self.assertEqual(thresholds.catalyst_threshold, 0.85)

        defaults = AlertThresholds()
        self.assertIsNone(defaults.pct_change_1d)
        self.assertEqual(defaults.price_above, {})
        self.assertEqual(defaults.price_below, {})
        self.assertEqual(defaults.catalyst_threshold, 0.7)

        too_many_prices = {f"T{i}": 10.0 + i for i in range(51)}
        for bad_thresh in [
            {"pct_change_1d": 0.0},
            {"pct_change_1d": -1.0},
            {"pct_change_1d": 100.1},
            {"pct_change_1d": True},
            {"pct_change_1d": math.nan},
            {"pct_change_1d": math.inf},
            {"catalyst_threshold": 0.05},
            {"catalyst_threshold": 1.0},
            {"catalyst_threshold": False},
            {"price_above": {"NVDA": 0}},
            {"price_above": {"NVDA": -5.0}},
            {"price_above": {"NVDA": math.inf}},
            {"price_above": {"NVDA": True}},
            {"price_above": {"BAD TICKER!": 10.0}},
            {"price_above": {"nvda": 100.0, "NVDA": 120.0}},
            {"price_below": too_many_prices},
            {"unknown": 1},
        ]:
            with self.subTest(bad_thresh=bad_thresh):
                with self.assertRaises(ValidationError):
                    AlertThresholds(**bad_thresh)

        digest = SpecialistDigest(
            bucket="equities_metals",
            summary="Gold and semiconductors rallied.",
            key_moves=["NVDA +3.2%"],
            catalysts=["Strong AI capex guidance"],
            risks=["Yield backup"],
            cited_urls=[
                "HTTPS://Reuters.COM/markets/1",
                "https://reuters.com/markets/1",
                "http://Example.ORG/Path?a=1",
            ],
        )
        self.assertTrue(digest.grounded)
        self.assertEqual(
            digest.cited_urls,
            ["https://reuters.com/markets/1", "http://example.org/Path?a=1"],
        )

        for bad_digest in [
            {"bucket": "invalid_bucket", "summary": "ok"},
            {"bucket": "crypto", "summary": "x" * 2001},
            {"bucket": "crypto", "summary": "ok", "cited_urls": ["javascript:alert(1)"]},
            {"bucket": "crypto", "summary": "ok", "cited_urls": ["ftp://example.com/a"]},
            {"bucket": "crypto", "summary": "ok", "cited_urls": ["https://127.0.0.1/internal"]},
            {"bucket": "crypto", "summary": "ok", "key_moves": ["   "]},
            {"bucket": "crypto", "summary": "ok", "extra_field": 1},
        ]:
            with self.subTest(bad_digest=bad_digest):
                with self.assertRaises(ValidationError):
                    SpecialistDigest(**bad_digest)

        sel = ModelSelection(
            tier="standard",
            model_spec="google/gemini-3.5-flash-lite",
            thinking_level="medium",
            max_output_tokens=2048,
            fallback_chain=("google/gemini-2.5-flash",),
            reason="scheduled briefing",
        )
        self.assertEqual(sel.tier, "standard")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            sel.tier = "deep"

        for bad_sel in [
            ("ultra", "m", "low", 100),
            ("fast", "m", "extreme", 100),
            ("fast", "  ", "low", 100),
            ("fast", "m", "low", 0),
            ("fast", "m", "low", True),
        ]:
            with self.assertRaises(ValueError):
                ModelSelection(*bad_sel)

        bundle = PrefetchBundle(
            prices={"NVDA": {"price": 140.0}},
            crypto={"bitcoin": {"usd": 95000.0}},
            news_items=[{"title": "Beat"}],
            rss_items=[{"title": "Macro"}],
            errors=[],
            compact_text="NVDA $140",
        )
        self.assertEqual(bundle.prices["NVDA"]["price"], 140.0)

        alert_res = AlertCheckResult(
            triggered=True,
            numeric_triggers=["NVDA +4.1%"],
            catalyst_triggers=["FOMC surprise"],
            jev_outage=False,
            reason="numeric and catalyst trigger",
        )
        self.assertTrue(alert_res.triggered)

        route = RouteDecision(
            tier="tier_2",
            reason="complex multi-bucket briefing",
            tools=("get_market_snapshot", "send_email"),
            synth_model=sel,
            worker_models={"crypto": sel},
            allow_web_search=True,
            untrusted_pinned=False,
            effective_scope={"tickers": ["NVDA"]},
        )
        self.assertEqual(route.tier, "tier_2")
        with self.assertRaises(ValueError):
            RouteDecision(tier="tier_99", reason="bad", tools=(), synth_model=sel)

        mr = MapReduceResult(
            digests=[digest],
            worker_tokens=850,
            failed_buckets=["crypto"],
            fallback_slices=["crypto raw"],
        )
        self.assertEqual(mr.worker_tokens, 850)
        self.assertEqual(len(mr.digests), 1)

    def test_schedule_alert_fields_and_codec_roundtrip(self) -> None:
        up = ScheduleUpsertInput(
            schedule_id="gold-alert",
            label="Gold Alert",
            kind="interval",
            every_minutes=30,
            alert_only=True,
            alert_thresholds={
                "pct_change_1d": 2.0,
                "price_above": {"xau": 2700},
                "price_below": {"xau": 2550},
                "catalyst_threshold": 0.75,
            },
        )
        self.assertTrue(up.alert_only)
        self.assertEqual(up.alert_thresholds.price_above, {"XAU": 2700.0})

        rec = ScheduleRecord(
            id="gold-alert",
            label="Gold Alert",
            kind="interval",
            every_minutes=30,
            alert_only=True,
            alert_thresholds=up.alert_thresholds,
        )
        self.assertTrue(rec.alert_only)
        self.assertEqual(rec.alert_thresholds.pct_change_1d, 2.0)

        with self.assertRaises(ValidationError):
            ScheduleUpsertInput(
                schedule_id="bad-alert",
                label="Bad",
                kind="interval",
                every_minutes=30,
                alert_only=True,
                alert_thresholds={"pct_change_1d": -5.0},
            )

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "codec_alert.db"
            init_db(db_path)
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute(
                    "INSERT INTO users (user_id, email, reply_to, profile_json, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    ("alice", "a@example.com", "a@agent.example.com", "{}", "2026-12-10T00:00:00Z", "2026-12-10T00:00:00Z"),
                )
                sched_dict = {
                    "id": "gold-alert",
                    "label": "Gold Alert",
                    "enabled": True,
                    "kind": "interval",
                    "timezone": "UTC",
                    "days": ["all"],
                    "every_minutes": 30,
                    "alert_only": True,
                    "alert_thresholds": up.alert_thresholds.model_dump(exclude_none=True),
                    "last_run_at": None,
                    "next_run_at": "2026-12-10T01:00:00+00:00",
                }
                _upsert_schedule_row(conn, "alice", sched_dict)
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM schedules WHERE user_id = ? AND schedule_id = ?",
                    ("alice", "gold-alert"),
                ).fetchone()
                loaded = _schedule_row_to_dict(row)
            finally:
                conn.close()

        self.assertTrue(loaded["alert_only"])
        self.assertEqual(loaded["alert_thresholds"]["price_above"], {"XAU": 2700.0})
        self.assertEqual(loaded["alert_thresholds"]["price_below"], {"XAU": 2550.0})
        self.assertEqual(loaded["alert_thresholds"]["pct_change_1d"], 2.0)
        self.assertEqual(loaded["alert_thresholds"]["catalyst_threshold"], 0.75)
        roundtripped = ScheduleRecord.model_validate(
            {k: v for k, v in loaded.items() if k not in {"failure_count", "backoff_until"}}
        )
        self.assertTrue(roundtripped.alert_only)
        self.assertEqual(roundtripped.alert_thresholds, up.alert_thresholds)


if __name__ == "__main__":
    unittest.main()
