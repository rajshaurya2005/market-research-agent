from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import sqlite3
import threading
import time
import unittest
from typing import Any
from unittest import mock

import resend
from starlette.requests import Request
from starlette.testclient import TestClient

import run_market_agent
from market_agent import db as db_mod
from tests.helpers import TempDbTestCase
from market_agent.webhook_server import (
    MAX_WEBHOOK_BODY_BYTES,
    _PayloadTooLargeError,
    _read_bounded_body,
    create_webhook_app,
    is_auto_reply_headers,
)


class _StubDispatcher:
    def __init__(self, in_flight: list[str] | None = None) -> None:
        self._in_flight = list(in_flight or [])
        self.dispatched: list[dict[str, Any]] = []

    def in_flight_users(self) -> list[str]:
        return list(self._in_flight)

    def dispatch_user(
        self,
        user_id: str,
        *,
        reason: str = "tick",
        email_ids: list[str] | None = None,
        skip_inbox_poll: bool = False,
    ) -> bool:
        self.dispatched.append(
            {
                "user_id": user_id,
                "reason": reason,
                "email_ids": list(email_ids or []),
                "skip_inbox_poll": skip_inbox_poll,
            }
        )
        return True


def _sign_payload(
    payload: str,
    *,
    raw_secret: bytes,
    svix_id: str,
    svix_timestamp: str | None = None,
) -> dict[str, str]:
    ts = svix_timestamp if svix_timestamp is not None else str(int(time.time()))
    signed_content = f"{svix_id}.{ts}.{payload}".encode("utf-8")
    digest = hmac.new(raw_secret, signed_content, hashlib.sha256).digest()
    signature = "v1," + base64.b64encode(digest).decode("ascii")
    return {
        "svix-id": svix_id,
        "svix-timestamp": ts,
        "svix-signature": signature,
        "content-type": "application/json",
    }


class WebhookHardeningTests(TempDbTestCase):
    db_filename = "test_agent.db"
    default_user = ("alice", "alice@example.com", "alice-inbox@example.com", "UTC")

    def extra_env(self) -> dict[str, str]:
        return {
            "RESEND_WEBHOOK_SECRET": self.webhook_secret,
            "EMAIL_FROM": "Market Agent <agent@example.com>",
            "EMAIL_REPLY_TO": "reply@example.com",
        }

    def setUp(self) -> None:
        self.raw_secret = b"unit-test-webhook-secret-bytes!!"
        self.webhook_secret = "whsec_" + base64.b64encode(self.raw_secret).decode("ascii")
        super().setUp()
        self.dispatcher = _StubDispatcher()
        self.app = create_webhook_app(self.dispatcher, webhook_secret=self.webhook_secret)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_oversized_body_returns_413_with_content_length(self) -> None:
        oversized = b"x" * (MAX_WEBHOOK_BODY_BYTES + 1)
        with mock.patch.object(resend.Webhooks, "verify") as mock_verify:
            resp = self.client.post(
                "/webhooks/resend",
                content=oversized,
                headers={
                    "svix-id": "msg_oversize_1",
                    "svix-timestamp": str(int(time.time())),
                    "svix-signature": "v1,dummy",
                },
            )
        self.assertEqual(resp.status_code, 413)
        mock_verify.assert_not_called()

    def test_oversized_body_returns_413_streaming_without_content_length(self) -> None:
        def _chunk_stream():
            chunk = b"a" * 65_536
            for _ in range(5):
                yield chunk

        with mock.patch.object(resend.Webhooks, "verify") as mock_verify:
            resp = self.client.post(
                "/webhooks/resend",
                content=_chunk_stream(),
                headers={
                    "svix-id": "msg_oversize_stream",
                    "svix-timestamp": str(int(time.time())),
                    "svix-signature": "v1,dummy",
                    "content-length": "not-a-number",
                },
            )
        self.assertEqual(resp.status_code, 413)
        mock_verify.assert_not_called()

    def test_read_bounded_body_aborts_stream_early_without_full_buffering(self) -> None:
        chunks_pulled = 0

        async def _receive() -> dict[str, Any]:
            nonlocal chunks_pulled
            chunks_pulled += 1
            return {
                "type": "http.request",
                "body": b"z" * 65_536,
                "more_body": chunks_pulled < 20,
            }

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/webhooks/resend",
            "headers": [],
        }
        req = Request(scope, receive=_receive)
        with self.assertRaises(_PayloadTooLargeError):
            asyncio.run(_read_bounded_body(req, MAX_WEBHOOK_BODY_BYTES))
        self.assertEqual(chunks_pulled, 5)

    def test_invalid_utf8_returns_400(self) -> None:
        with mock.patch.object(resend.Webhooks, "verify") as mock_verify:
            resp = self.client.post(
                "/webhooks/resend",
                content=b"\xff\xfe\x80\x81",
                headers={
                    "svix-id": "msg_bad_utf8",
                    "svix-timestamp": str(int(time.time())),
                    "svix-signature": "v1,dummy",
                },
            )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("UTF-8", resp.json()["error"])
        mock_verify.assert_not_called()

    def test_missing_or_empty_svix_headers_returns_400_before_verify_and_db(self) -> None:
        payload = json.dumps({"type": "email.received", "data": {"email_id": "em_1"}})
        header_variants = [
            {"svix-timestamp": "1700000000", "svix-signature": "v1,abc"},
            {"svix-id": "   ", "svix-timestamp": "1700000000", "svix-signature": "v1,abc"},
            {"svix-id": "msg_1", "svix-signature": "v1,abc"},
            {"svix-id": "msg_1", "svix-timestamp": "1700000000"},
            {"svix-id": "msg_1", "svix-timestamp": "", "svix-signature": ""},
        ]
        with mock.patch.object(resend.Webhooks, "verify") as mock_verify:
            for hdrs in header_variants:
                resp = self.client.post("/webhooks/resend", content=payload.encode("utf-8"), headers=hdrs)
                self.assertEqual(resp.status_code, 400, msg=f"Failed for headers={hdrs}")
        mock_verify.assert_not_called()

        with db_mod.connect_db(self.db_path) as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM webhook_events").fetchone()
        self.assertEqual(row["cnt"], 0)

    def test_string_to_normalized_without_char_split(self) -> None:
        payload = json.dumps(
            {
                "type": "email.received",
                "data": {
                    "email_id": "em_str_to_1",
                    "from": "Alice <alice@example.com>",
                    "to": "alice-inbox@example.com",
                },
            }
        )
        headers = _sign_payload(payload, raw_secret=self.raw_secret, svix_id="msg_str_to_1")
        captured_to: list[list[str]] = []
        original_resolve = db_mod.resolve_user_for_inbound

        def _spy_resolve(*, to_addresses=None, from_address="", db_path=None):
            captured_to.append(list(to_addresses or []))
            return original_resolve(to_addresses=to_addresses, from_address=from_address, db_path=db_path)

        with mock.patch("market_agent.webhook_server.resolve_user_for_inbound", side_effect=_spy_resolve):
            resp = self.client.post("/webhooks/resend", content=payload.encode("utf-8"), headers=headers)

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "dispatched")
        self.assertEqual(body["user_id"], "alice")
        self.assertEqual(captured_to, [["alice-inbox@example.com"]])
        self.assertEqual(len(self.dispatcher.dispatched), 1)
        self.assertEqual(self.dispatcher.dispatched[0]["email_ids"], ["em_str_to_1"])

    def test_invalid_schema_returns_400_and_other_event_ignored(self) -> None:
        bad_payload = json.dumps({"type": "", "data": {"email_id": "em_x"}})
        bad_headers = _sign_payload(bad_payload, raw_secret=self.raw_secret, svix_id="msg_bad_schema")
        bad_resp = self.client.post("/webhooks/resend", content=bad_payload.encode("utf-8"), headers=bad_headers)
        self.assertEqual(bad_resp.status_code, 400)

        sent_payload = json.dumps(
            {
                "type": "email.sent",
                "data": {"email_id": "em_sent_1", "to": "alice@example.com", "extra_field": {"nested": True}},
            }
        )
        sent_headers = _sign_payload(sent_payload, raw_secret=self.raw_secret, svix_id="msg_sent_1")
        sent_resp = self.client.post("/webhooks/resend", content=sent_payload.encode("utf-8"), headers=sent_headers)
        self.assertEqual(sent_resp.status_code, 200)
        self.assertEqual(sent_resp.json(), {"status": "ignored", "type": "email.sent"})

    def test_auto_reply_headers_detection(self) -> None:
        self.assertTrue(is_auto_reply_headers({"Auto-Submitted": "auto-replied"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"auto-submitted": "auto-generated"}, sender="alice@example.com"))
        self.assertFalse(is_auto_reply_headers({"Auto-Submitted": "no"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"Precedence": "bulk"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"Precedence": "junk"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"Precedence": "list"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"Precedence": "auto_reply"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"X-Auto-Response-Suppress": "All"}, sender="alice@example.com"))
        self.assertFalse(is_auto_reply_headers({"X-Auto-Response-Suppress": "None"}, sender="alice@example.com"))
        self.assertTrue(is_auto_reply_headers({"Return-Path": " <> "}, sender="alice@example.com"))
        self.assertTrue(
            is_auto_reply_headers(
                [
                    {"name": "X-Custom", "value": "1"},
                    {"name": "Auto-Submitted", "value": "auto-replied"},
                ],
                sender="alice@example.com",
            )
        )
        self.assertTrue(is_auto_reply_headers(None, sender="Mail Delivery Subsystem <MAILER-DAEMON@mx.example.com>"))
        self.assertTrue(is_auto_reply_headers(None, sender="postmaster@example.com"))
        self.assertTrue(is_auto_reply_headers(None, sender="Market Agent <agent@example.com>"))
        self.assertTrue(is_auto_reply_headers(None, sender="reply@example.com"))
        self.assertFalse(is_auto_reply_headers(None, sender="alice@example.com"))

        with mock.patch.dict(os.environ, {"EMAIL_FROM": "", "EMAIL_REPLY_TO": ""}, clear=False):
            self.assertFalse(is_auto_reply_headers(None, sender="alice@example.com"))

    def test_webhook_ignores_auto_reply_cleanly(self) -> None:
        payload = json.dumps(
            {
                "type": "email.received",
                "data": {
                    "email_id": "em_ooo_1",
                    "from": "alice@example.com",
                    "to": ["alice-inbox@example.com"],
                    "headers": [{"name": "Auto-Submitted", "value": "auto-replied"}],
                },
            }
        )
        headers = _sign_payload(payload, raw_secret=self.raw_secret, svix_id="msg_ooo_1")
        resp = self.client.post("/webhooks/resend", content=payload.encode("utf-8"), headers=headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ignored")
        self.assertEqual(resp.json()["reason"], "auto_reply")
        self.assertEqual(self.dispatcher.dispatched, [])

    def test_duplicate_svix_id_returns_duplicate(self) -> None:
        payload = json.dumps(
            {
                "type": "email.received",
                "data": {
                    "email_id": "em_dup_1",
                    "from": "alice@example.com",
                    "to": ["alice-inbox@example.com"],
                },
            }
        )
        headers = _sign_payload(payload, raw_secret=self.raw_secret, svix_id="msg_dup_1")
        first = self.client.post("/webhooks/resend", content=payload.encode("utf-8"), headers=headers)
        second = self.client.post("/webhooks/resend", content=payload.encode("utf-8"), headers=headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "dispatched")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["status"], "duplicate")
        self.assertEqual(len(self.dispatcher.dispatched), 1)

    def test_health_leaks_zero_user_ids(self) -> None:
        dispatcher = _StubDispatcher(in_flight=["alice-secret-uid", "bob-secret-uid"])
        app = create_webhook_app(dispatcher, webhook_secret=self.webhook_secret)
        with TestClient(app) as client:
            resp = client.get("/health")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["in_flight_count"], 2)
        self.assertNotIn("in_flight", data)
        self.assertNotIn("users", data)
        self.assertNotIn("alice-secret-uid", resp.text)
        self.assertNotIn("bob-secret-uid", resp.text)


class CliServeHardeningTests(TempDbTestCase):
    db_filename = "cli_agent.db"
    init_db_on_setup = False
    patch_env_on_setup = False

    def test_run_serve_sets_env_defaults_before_dispatcher_and_app_init(self) -> None:
        observed_env: list[tuple[str, str | None, str | None]] = []

        def _fake_init_db(*_args, **_kwargs):
            observed_env.append(
                ("init_db", os.environ.get("MARKET_AGENT_SERVER_MODE"), os.environ.get("JEV_GUARD_MODE"))
            )
            return self.db_path

        class _FakeDispatcher:
            def __init__(self, *, max_workers: int = 8) -> None:
                observed_env.append(
                    ("dispatcher", os.environ.get("MARKET_AGENT_SERVER_MODE"), os.environ.get("JEV_GUARD_MODE"))
                )

            def dispatch_due_users(self, *, check_inbox_all: bool = False) -> list[str]:
                return []

            def shutdown(self, *, wait: bool = True) -> None:
                return None

        def _fake_create_app(_dispatcher):
            observed_env.append(
                ("webhook_app", os.environ.get("MARKET_AGENT_SERVER_MODE"), os.environ.get("JEV_GUARD_MODE"))
            )
            return object()

        clean_env = {k: v for k, v in os.environ.items() if k not in {"MARKET_AGENT_SERVER_MODE", "JEV_GUARD_MODE"}}
        clean_env["AGENT_DB_PATH"] = str(self.db_path)

        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(run_market_agent, "init_db", side_effect=_fake_init_db),
            mock.patch.object(run_market_agent, "MultiUserDispatcher", _FakeDispatcher),
            mock.patch.object(run_market_agent, "create_webhook_app", side_effect=_fake_create_app),
            mock.patch.object(run_market_agent.uvicorn, "run"),
        ):
            run_market_agent.run_serve(host="127.0.0.1", port=8765, workers=2)
            self.assertEqual(os.environ.get("MARKET_AGENT_SERVER_MODE"), "1")
            self.assertEqual(os.environ.get("JEV_GUARD_MODE"), "required")

        self.assertEqual(
            observed_env,
            [
                ("init_db", "1", "required"),
                ("dispatcher", "1", "required"),
                ("webhook_app", "1", "required"),
            ],
        )

    def test_configure_serve_environment_preserves_explicit_guard_mode_and_fills_blank(self) -> None:
        with mock.patch.dict(os.environ, {"JEV_GUARD_MODE": "off"}, clear=False):
            run_market_agent.configure_serve_environment()
            self.assertEqual(os.environ["MARKET_AGENT_SERVER_MODE"], "1")
            self.assertEqual(os.environ["JEV_GUARD_MODE"], "off")

        with mock.patch.dict(os.environ, {"JEV_GUARD_MODE": "   "}, clear=False):
            run_market_agent.configure_serve_environment()
            self.assertEqual(os.environ["MARKET_AGENT_SERVER_MODE"], "1")
            self.assertEqual(os.environ["JEV_GUARD_MODE"], "required")

    def test_main_serve_invokes_run_serve_with_env_defaults(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k not in {"MARKET_AGENT_SERVER_MODE", "JEV_GUARD_MODE"}}
        clean_env["AGENT_DB_PATH"] = str(self.db_path)
        observed: dict[str, str | None] = {}

        def _fake_run_serve(**_kwargs) -> None:
            observed["server_mode"] = os.environ.get("MARKET_AGENT_SERVER_MODE")
            observed["guard_mode"] = os.environ.get("JEV_GUARD_MODE")

        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(run_market_agent, "run_serve", side_effect=_fake_run_serve),
        ):
            run_market_agent.main(["--serve", "--port", "8081", "--workers", "2"])

        self.assertEqual(observed, {"server_mode": "1", "guard_mode": "required"})

    def test_cli_rejects_invalid_numeric_and_user_args(self) -> None:
        invalid_invocations = [
            ["--serve", "--port", "0"],
            ["--serve", "--port", "70000"],
            ["--serve", "--workers", "0"],
            ["--serve", "--schedule-seconds", "0"],
            ["--serve", "--poll-seconds", "-1"],
            ["--daemon", "--poll-seconds", "0"],
            ["--add-user", "u1", "--email", "not-an-email"],
            ["--add-user", "u1", "--email", "a@b@c.com"],
            ["--add-user", "u1", "--email", "u1@example.com\r\nBcc: evil@example.com"],
            ["--add-user", "u1", "--email", "u1@example.com", "--timezone", "Invalid/Zone"],
        ]
        with mock.patch.dict(os.environ, {"AGENT_DB_PATH": str(self.db_path)}, clear=False):
            for argv in invalid_invocations:
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
                    run_market_agent.main(argv)
                self.assertEqual(ctx.exception.code, 2, msg=f"Unexpected exit for {argv}")

    def test_cli_add_and_list_users_preserved(self) -> None:
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"AGENT_DB_PATH": str(self.db_path)}, clear=False),
            contextlib.redirect_stdout(out),
        ):
            run_market_agent.main(
                [
                    "--add-user",
                    "bob",
                    "--email",
                    "bob@example.com",
                    "--reply-to",
                    "bob-inbox@example.com",
                    "--timezone",
                    "Asia/Kolkata",
                ]
            )
            run_market_agent.main(["--list-users"])
        output = out.getvalue()
        self.assertIn("Saved user 'bob'", output)
        self.assertIn("bob@example.com", output)
        self.assertIn("Asia/Kolkata", output)

    def test_scheduler_loop_catches_sqlite_error_cleanly(self) -> None:
        stop_event = threading.Event()
        calls = 0

        class _FailingDispatcher:
            def dispatch_due_users(self, *, check_inbox_all: bool = False) -> list[str]:
                nonlocal calls
                calls += 1
                stop_event.set()
                raise sqlite3.OperationalError("database is locked")

        run_market_agent._scheduler_loop(_FailingDispatcher(), stop_event, schedule_seconds=1, poll_seconds=0)
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
