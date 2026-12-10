from __future__ import annotations

import datetime as dt
import os
import sqlite3
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.helpers import temp_db

from market_agent.config_store import (
    MAX_CRYPTO,
    MAX_CRYPTO_IDS,
    MAX_FEEDBACK_RULES,
    MAX_FEEDS,
    MAX_METALS,
    MAX_NEWS_FEEDS,
    MAX_SCHEDULES,
    MAX_SPOT_METALS,
    MAX_TICKERS,
    MAX_TOPICS,
    load_profile,
    mutate_profile,
    remove_profile_item,
    save_profile,
    update_profile_data,
)
from market_agent.db import (
    COOLDOWN_REPLY_HOURLY_LIMIT,
    INBOUND_DAILY_LIMIT,
    INBOUND_HOURLY_LIMIT,
    OUTBOUND_DAILY_LIMIT,
    WEB_SEARCH_DAILY_LIMIT,
    check_and_record_rate_limit,
    check_rate_limit,
    connect_db,
    create_user,
    extract_email_address,
    get_processed_email_ids,
    init_db,
    is_email_processed,
    mark_email_status,
    query_due_schedule_users,
    record_rate_limit_event,
    record_schedule_failure,
    record_webhook_event,
    reset_schedule_failure,
    resolve_user_for_inbound,
)
from market_agent.scheduler import (
    MAX_DAILY_TIMES,
    MIN_INTERVAL_MINUTES,
    compute_next_run_at,
    get_due_schedules,
    mark_schedules_run,
    remove_schedule_by_id,
)


class TestDbHardening(unittest.TestCase):
    def test_pragmas_connection_closing_and_reinit_after_delete(self) -> None:
        with temp_db("pragmas.db") as db_path:

            conn = connect_db(db_path)
            try:
                journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                busy = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
                fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
                self.assertEqual(str(journal).lower(), "wal")
                self.assertEqual(int(busy), 15000)
                self.assertEqual(int(fk), 1)
            finally:
                conn.close()

            closed_flags: list[bool] = []
            real_connect_db = connect_db

            class TrackingConn(sqlite3.Connection):
                def close(self) -> None:
                    closed_flags.append(True)
                    super().close()

            def _wrapped_connect(path: Path | None = None, *, isolation_level: str | None = "") -> sqlite3.Connection:
                c = sqlite3.connect(
                    str((path or db_path).resolve()),
                    timeout=30.0,
                    isolation_level=isolation_level,
                    factory=TrackingConn,
                )
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout = 15000;")
                c.execute("PRAGMA foreign_keys = ON;")
                return c

            with patch("market_agent.db.connect_db", side_effect=_wrapped_connect):
                create_user("u1", email="u1@example.com", reply_to="u1@in.example.com", db_path=db_path)
                self.assertGreaterEqual(len(closed_flags), 1)

            db_path.unlink()
            for suffix in ("-wal", "-shm"):
                side = Path(str(db_path) + suffix)
                if side.exists():
                    side.unlink()

            init_db(db_path, migrate_legacy=False)
            conn2 = real_connect_db(db_path)
            try:
                self.assertEqual(str(conn2.execute("PRAGMA journal_mode;").fetchone()[0]).lower(), "wal")
                tables = {
                    r[0]
                    for r in conn2.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                self.assertIn("rate_limit_events", tables)
            finally:
                conn2.close()

    def test_extract_email_address_hardening(self) -> None:
        self.assertEqual(extract_email_address("Alice <ALICE@Example.COM>"), "alice@example.com")
        self.assertEqual(extract_email_address("bob@example.com"), "bob@example.com")
        self.assertEqual(extract_email_address("<carol@example.com>"), "carol@example.com")
        self.assertEqual(extract_email_address("a@b.com, c@d.com"), "")
        self.assertEqual(extract_email_address("<a@b.com> <c@d.com>"), "")
        self.assertEqual(extract_email_address("a@b.com\r\nBcc: evil@x.com"), "")
        self.assertEqual(extract_email_address("not-an-email"), "")
        self.assertEqual(extract_email_address("@example.com"), "")
        self.assertEqual(extract_email_address("user@"), "")
        self.assertEqual(extract_email_address(""), "")

    def test_unique_indexes_and_create_user_integrity_error(self) -> None:
        with temp_db("unique.db") as db_path:

            create_user("alice", email="shared@example.com", reply_to="alice@in.example.com", db_path=db_path)
            create_user("bob", email="shared@example.com", reply_to="bob@in.example.com", db_path=db_path)

            with self.assertRaises(ValueError):
                create_user("charlie", email="charlie@example.com", reply_to="alice@in.example.com", db_path=db_path)

            with self.assertRaises(ValueError):
                create_user("dave", email="shared@example.com", reply_to="bob@in.example.com", db_path=db_path)

            create_user("empty1", email="", reply_to="", db_path=db_path)
            create_user("empty2", email="", reply_to="", db_path=db_path)

    def test_resolve_user_for_inbound_requires_both_to_and_from(self) -> None:
        with temp_db("inbound.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            self.assertEqual(
                resolve_user_for_inbound(
                    to_addresses=["Agent <alice@in.example.com>"],
                    from_address="Alice <ALICE@example.com>",
                    db_path=db_path,
                ),
                "alice",
            )
            self.assertIsNone(
                resolve_user_for_inbound(
                    to_addresses=["alice@in.example.com"],
                    from_address="",
                    db_path=db_path,
                )
            )
            self.assertIsNone(
                resolve_user_for_inbound(
                    to_addresses=[],
                    from_address="alice@example.com",
                    db_path=db_path,
                )
            )
            self.assertIsNone(
                resolve_user_for_inbound(
                    to_addresses=["alice@in.example.com"],
                    from_address="attacker@evil.com",
                    db_path=db_path,
                )
            )
            self.assertIsNone(
                resolve_user_for_inbound(
                    to_addresses=["wrong@in.example.com"],
                    from_address="alice@example.com",
                    db_path=db_path,
                )
            )
            self.assertIsNone(
                resolve_user_for_inbound(
                    to_addresses=["other@in.example.com"],
                    from_address="other@example.com",
                    db_path=db_path,
                )
            )

    def test_legacy_migration_and_processed_email_helpers(self) -> None:
        with temp_db("legacy.db", init=False) as db_path:
            conn = sqlite3.connect(str(db_path))
            try:
                conn.executescript(
                    """
                    CREATE TABLE users (
                        user_id TEXT PRIMARY KEY,
                        email TEXT NOT NULL DEFAULT '',
                        reply_to TEXT NOT NULL DEFAULT '',
                        profile_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE schedules (
                        user_id TEXT NOT NULL,
                        schedule_id TEXT NOT NULL,
                        label TEXT NOT NULL,
                        enabled INTEGER NOT NULL DEFAULT 1,
                        kind TEXT NOT NULL,
                        timezone TEXT NOT NULL DEFAULT 'UTC',
                        config_json TEXT NOT NULL,
                        last_run_at TEXT,
                        next_run_at TEXT,
                        PRIMARY KEY (user_id, schedule_id)
                    );
                    CREATE TABLE processed_emails (
                        email_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        processed_at TEXT NOT NULL,
                        PRIMARY KEY (user_id, email_id)
                    );
                    INSERT INTO users VALUES ('alice', 'alice@example.com', 'alice@in.example.com', '{}', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
                    INSERT INTO processed_emails VALUES ('old-e1', 'alice', '2026-01-01T00:00:00+00:00');
                    INSERT INTO schedules VALUES ('alice', 's1', 'S1', 1, 'interval', 'UTC', '{"every_minutes": 60}', NULL, '2026-01-01T01:00:00+00:00');
                    """
                )
            finally:
                conn.close()

            init_db(db_path, migrate_legacy=False)
            init_db(db_path, migrate_legacy=False)

            self.assertTrue(is_email_processed("old-e1", user_id="alice", db_path=db_path))
            self.assertEqual(get_processed_email_ids("alice", status="processed", db_path=db_path), {"old-e1"})

            mark_email_status("alice", "e-q", "quarantined", db_path=db_path)
            mark_email_status("alice", "e-p", "processed", db_path=db_path)
            self.assertEqual(get_processed_email_ids("alice", db_path=db_path), {"old-e1", "e-q", "e-p"})
            self.assertEqual(get_processed_email_ids("alice", status="quarantined", db_path=db_path), {"e-q"})
            self.assertTrue(is_email_processed("e-q", user_id="alice", db_path=db_path))
            self.assertTrue(is_email_processed("e-q", db_path=db_path))
            self.assertFalse(is_email_processed("missing", user_id="alice", db_path=db_path))

            with self.assertRaises(ValueError):
                mark_email_status("alice", "e-bad", "unknown", db_path=db_path)
            with self.assertRaises(ValueError):
                mark_email_status("alice", "   ", "processed", db_path=db_path)

            prof = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(prof["inbox"]["processed_email_ids"], [])
            prof["agent"]["name"] = "Atlas"
            save_profile(prof, user_id="alice", db_path=db_path)
            self.assertEqual(get_processed_email_ids("alice", db_path=db_path), {"old-e1", "e-q", "e-p"})

    def test_record_webhook_event_validation_and_pruning(self) -> None:
        with temp_db("webhooks.db") as db_path:

            with self.assertRaises(ValueError):
                record_webhook_event("", "email.received", db_path=db_path)
            with self.assertRaises(ValueError):
                record_webhook_event("   ", "email.received", db_path=db_path)

            old_iso = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=10)).isoformat(timespec="seconds")
            conn = connect_db(db_path)
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO webhook_events (svix_id, event_type, received_at) VALUES (?, ?, ?)",
                        ("svix-old", "email.received", old_iso),
                    )
            finally:
                conn.close()

            self.assertTrue(record_webhook_event("svix-new", "email.received", db_path=db_path))
            self.assertFalse(record_webhook_event("svix-new", "email.received", db_path=db_path))

            conn2 = connect_db(db_path)
            try:
                ids = {r["svix_id"] for r in conn2.execute("SELECT svix_id FROM webhook_events").fetchall()}
                self.assertEqual(ids, {"svix-new"})
            finally:
                conn2.close()

    def test_rate_limiting_constants_atomicity_and_pruning(self) -> None:
        self.assertEqual(INBOUND_HOURLY_LIMIT, 5)
        self.assertEqual(INBOUND_DAILY_LIMIT, 20)
        self.assertEqual(OUTBOUND_DAILY_LIMIT, 20)
        self.assertEqual(WEB_SEARCH_DAILY_LIMIT, 15)
        self.assertEqual(COOLDOWN_REPLY_HOURLY_LIMIT, 1)

        with temp_db("rl.db") as db_path:

            t0 = dt.datetime(2026, 12, 7, 10, 0, 0, tzinfo=dt.timezone.utc)
            self.assertFalse(check_and_record_rate_limit("alice", "inbound", 0, 3600, db_path=db_path, now_utc=t0))
            with self.assertRaises(ValueError):
                check_and_record_rate_limit("alice", "inbound", 5, 0, db_path=db_path, now_utc=t0)
            with self.assertRaises(ValueError):
                check_and_record_rate_limit("alice", "  ", 5, 60, db_path=db_path, now_utc=t0)

            record_rate_limit_event("alice", "old_bucket", db_path=db_path, now_utc=t0 - dt.timedelta(hours=50))
            self.assertTrue(check_rate_limit("alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0))
            self.assertTrue(check_and_record_rate_limit("alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0))
            self.assertTrue(
                check_and_record_rate_limit(
                    "alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0 + dt.timedelta(seconds=10)
                )
            )
            self.assertFalse(
                check_and_record_rate_limit(
                    "alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0 + dt.timedelta(seconds=20)
                )
            )
            self.assertFalse(
                check_rate_limit("alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0 + dt.timedelta(seconds=20))
            )
            self.assertTrue(
                check_and_record_rate_limit(
                    "alice", "inbound", 2, 3600, db_path=db_path, now_utc=t0 + dt.timedelta(seconds=3601)
                )
            )

            conn = connect_db(db_path)
            try:
                old_rows = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM rate_limit_events WHERE bucket = 'old_bucket'"
                ).fetchone()["cnt"]
                self.assertEqual(int(old_rows), 0)
            finally:
                conn.close()

            results: list[bool] = []
            lock = threading.Lock()
            barrier = threading.Barrier(8)

            def _worker() -> None:
                barrier.wait()
                allowed = check_and_record_rate_limit("bob", "concurrent", 3, 3600, db_path=db_path, now_utc=t0)
                with lock:
                    results.append(allowed)

            threads = [threading.Thread(target=_worker) for _ in range(8)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            self.assertEqual(sum(results), 3)


class TestConfigStoreHardening(unittest.TestCase):
    def test_mutate_profile_single_transaction_and_rollback(self) -> None:
        with temp_db("cfg.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            connect_calls = 0
            real_connect = connect_db

            def _counting_connect(*args, **kwargs):
                nonlocal connect_calls
                connect_calls += 1
                return real_connect(*args, **kwargs)

            with patch("market_agent.config_store.connect_db", side_effect=_counting_connect):
                updated = mutate_profile(
                    lambda p: {**p, "agent": {"name": "Orion", "tone": "sharp"}},
                    user_id="alice",
                    db_path=db_path,
                )
            self.assertEqual(connect_calls, 1)
            self.assertEqual(updated["agent"]["name"], "Orion")

            def _failing_mutator(p: dict) -> dict:
                p["agent"]["name"] = "Corrupted"
                raise RuntimeError("boom")

            closed_on_error: list[bool] = []

            class ClosingTrackingConn(sqlite3.Connection):
                def close(self) -> None:
                    closed_on_error.append(True)
                    super().close()

            def _tracking_connect(path: Path | None = None, *, isolation_level: str | None = "") -> sqlite3.Connection:
                c = sqlite3.connect(
                    str((path or db_path).resolve()),
                    timeout=30.0,
                    isolation_level=isolation_level,
                    factory=ClosingTrackingConn,
                )
                c.row_factory = sqlite3.Row
                c.execute("PRAGMA busy_timeout = 15000;")
                c.execute("PRAGMA foreign_keys = ON;")
                return c

            with patch("market_agent.config_store.connect_db", side_effect=_tracking_connect):
                with self.assertRaises(RuntimeError):
                    mutate_profile(_failing_mutator, user_id="alice", db_path=db_path)

            self.assertEqual(len(closed_on_error), 1)
            reloaded = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(reloaded["agent"]["name"], "Orion")

    def test_protected_fields_blocked_in_update_and_remove(self) -> None:
        with temp_db("protect.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            for bad_patch in (
                {"user": {"email": "evil@attacker.com"}},
                {"user": "invalid"},
                {"inbox": {"reply_to": "evil@in.example.com"}},
                {"inbox": {"processed_email_ids": ["e1"]}},
                {"schedules": [{"id": "s1", "kind": "interval", "every_minutes": 60}]},
            ):
                with self.assertRaises(ValueError):
                    update_profile_data(bad_patch, user_id="alice", db_path=db_path)

            for bad_path in (
                "inbox",
                "inbox.processed_email_ids",
                "inbox.thread.references",
                "processed_email_ids",
                "schedules",
                "user.email",
            ):
                with self.assertRaises(ValueError):
                    remove_profile_item(bad_path, "x", user_id="alice", db_path=db_path)

            update_profile_data(
                {"user": {"timezone": "America/New_York"}, "tracking": {"tickers": ["NVDA", "AAPL"]}},
                user_id="alice",
                db_path=db_path,
            )
            res = remove_profile_item("tracking.tickers", "AAPL", user_id="alice", db_path=db_path)
            self.assertTrue(res["removed"])
            self.assertEqual(res["remaining"], ["NVDA"])

    def test_watchlist_quotas_and_https_only_feeds(self) -> None:
        with temp_db("quotas.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            update_profile_data(
                {
                    "tracking": {
                        "tickers": [f"T{i}" for i in range(MAX_TICKERS)],
                        "crypto_ids": [f"c{i}" for i in range(MAX_CRYPTO)],
                        "spot_metals": [f"M{i}" for i in range(MAX_METALS)],
                        "topics": [f"topic{i}" for i in range(MAX_TOPICS)],
                        "news_feeds": [
                            {"name": f"Feed {i}", "url": f"https://feeds.example.com/{i}.xml"}
                            for i in range(MAX_FEEDS)
                        ],
                    },
                    "feedback_rules": [f"Rule {i}" for i in range(MAX_FEEDBACK_RULES)],
                },
                replace_lists=True,
                user_id="alice",
                db_path=db_path,
            )

            with self.assertRaises(ValueError):
                update_profile_data({"tracking": {"tickers": ["EXTRA"]}}, user_id="alice", db_path=db_path)
            with self.assertRaises(ValueError):
                update_profile_data({"tracking": {"crypto_ids": ["extra"]}}, user_id="alice", db_path=db_path)
            with self.assertRaises(ValueError):
                update_profile_data({"tracking": {"spot_metals": ["XPT"]}}, user_id="alice", db_path=db_path)
            with self.assertRaises(ValueError):
                update_profile_data({"tracking": {"topics": ["extra"]}}, user_id="alice", db_path=db_path)
            with self.assertRaises(ValueError):
                update_profile_data(
                    {"tracking": {"news_feeds": ["https://feeds.example.com/extra.xml"]}},
                    user_id="alice",
                    db_path=db_path,
                )
            with self.assertRaises(ValueError):
                update_profile_data({"feedback_rules": ["One too many"]}, user_id="alice", db_path=db_path)

            self.assertEqual(MAX_CRYPTO_IDS, MAX_CRYPTO)
            self.assertEqual(MAX_SPOT_METALS, MAX_METALS)
            self.assertEqual(MAX_NEWS_FEEDS, MAX_FEEDS)

            for bad_url in (
                "http://insecure.example.com/rss",
                "file:///etc/passwd",
                "javascript:alert(1)",
                "https://user:pass@example.com/rss",
                "https://@example.com/rss",
                "https://",
                "https://example.com/" + ("a" * 500),
            ):
                with self.assertRaises(ValueError):
                    update_profile_data(
                        {"tracking": {"news_feeds": [{"name": "Bad", "url": bad_url}]}},
                        replace_lists=True,
                        user_id="alice",
                        db_path=db_path,
                    )


class TestSchedulerHardening(unittest.TestCase):
    def test_min_interval_max_daily_times_and_max_schedules(self) -> None:
        self.assertEqual(MIN_INTERVAL_MINUTES, 30)
        self.assertEqual(MAX_DAILY_TIMES, 4)
        self.assertEqual(MAX_SCHEDULES, 8)

        now = dt.datetime(2026, 12, 7, 10, 0, 0, tzinfo=dt.timezone.utc)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MIN_SCHEDULE_INTERVAL_MINUTES", None)
            with self.assertRaises(ValueError):
                compute_next_run_at({"kind": "interval", "every_minutes": 15}, after_utc=now)
            with self.assertRaises(ValueError):
                compute_next_run_at({"kind": "interval", "every_minutes": float("nan")}, after_utc=now)
            with self.assertRaises(ValueError):
                compute_next_run_at({"kind": "interval", "every_minutes": float("inf")}, after_utc=now)
            self.assertEqual(
                compute_next_run_at({"kind": "interval", "every_minutes": 30}, after_utc=now),
                "2026-12-07T10:30:00+00:00",
            )

        with patch.dict(os.environ, {"MIN_SCHEDULE_INTERVAL_MINUTES": "10"}):
            self.assertEqual(
                compute_next_run_at({"kind": "interval", "every_minutes": 10}, after_utc=now),
                "2026-12-07T10:10:00+00:00",
            )
            with self.assertRaises(ValueError):
                compute_next_run_at({"kind": "interval", "every_minutes": 5}, after_utc=now)

        self.assertIsNotNone(
            compute_next_run_at(
                {"kind": "daily", "times": ["08:00", "11:00", "14:00", "17:00"]},
                after_utc=now,
            )
        )
        with self.assertRaises(ValueError):
            compute_next_run_at(
                {"kind": "daily", "times": ["08:00", "10:00", "12:00", "14:00", "16:00"]},
                after_utc=now,
            )

        with temp_db("maxsched.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            eight = [
                {"id": f"s{i}", "label": f"S{i}", "enabled": True, "kind": "interval", "every_minutes": 60}
                for i in range(MAX_SCHEDULES)
            ]
            mutate_profile(lambda p: {**p, "schedules": eight}, user_id="alice", db_path=db_path)

            nine = eight + [
                {"id": "s-extra", "label": "Extra", "enabled": True, "kind": "interval", "every_minutes": 60}
            ]
            with self.assertRaises(ValueError):
                mutate_profile(lambda p: {**p, "schedules": nine}, user_id="alice", db_path=db_path)

            rem = remove_schedule_by_id("s0", user_id="alice", db_path=db_path)
            self.assertTrue(rem["removed"])
            self.assertEqual(len(rem["remaining"]), MAX_SCHEDULES - 1)

    def test_lead_time_and_anti_double_fire_anchor(self) -> None:
        with temp_db("lead.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            schedules = [
                {
                    "id": "daily-open",
                    "label": "Daily Open",
                    "enabled": True,
                    "kind": "daily",
                    "timezone": "UTC",
                    "times": ["09:30"],
                    "days": ["all"],
                    "next_run_at": "2026-12-07T09:30:00+00:00",
                },
                {
                    "id": "hourly-check",
                    "label": "Hourly Check",
                    "enabled": True,
                    "kind": "interval",
                    "timezone": "UTC",
                    "every_minutes": 60,
                    "days": ["all"],
                    "next_run_at": "2026-12-07T09:30:00+00:00",
                },
            ]
            mutate_profile(lambda p: {**p, "schedules": schedules}, user_id="alice", db_path=db_path)

            early = dt.datetime(2026, 12, 7, 9, 29, 15, tzinfo=dt.timezone.utc)
            too_early = dt.datetime(2026, 12, 7, 9, 28, 30, tzinfo=dt.timezone.utc)

            self.assertEqual(query_due_schedule_users("2026-12-07T09:28:30Z", db_path=db_path), [])
            self.assertEqual(query_due_schedule_users("2026-12-07T09:29:15Z", db_path=db_path), ["alice"])

            prof = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(get_due_schedules(prof, now_utc=too_early, user_id="alice", path=db_path), [])
            due = get_due_schedules(prof, now_utc=early, user_id="alice", path=db_path)
            self.assertEqual({s["id"] for s in due}, {"daily-open", "hourly-check"})

            advanced = mark_schedules_run(
                ["daily-open", "hourly-check"],
                ran_at_utc=early,
                user_id="alice",
                path=db_path,
            )
            by_id = {s["id"]: s for s in advanced}
            self.assertEqual(by_id["daily-open"]["next_run_at"], "2026-12-08T09:30:00+00:00")
            self.assertEqual(by_id["hourly-check"]["next_run_at"], "2026-12-07T10:30:00+00:00")

            prof_after = load_profile(user_id="alice", db_path=db_path)
            exact_boundary = dt.datetime(2026, 12, 7, 9, 30, 0, tzinfo=dt.timezone.utc)
            self.assertEqual(get_due_schedules(prof_after, now_utc=exact_boundary, user_id="alice", path=db_path), [])
            self.assertEqual(query_due_schedule_users("2026-12-07T09:30:00+00:00", db_path=db_path), [])

    def test_schedule_failure_backoff_skip_preserve_and_reset(self) -> None:
        with temp_db("backoff.db", user=("alice", "alice@example.com", "alice@in.example.com", "UTC")) as db_path:

            mutate_profile(
                lambda p: {
                    **p,
                    "schedules": [
                        {
                            "id": "gold-1h",
                            "label": "Gold 1h",
                            "enabled": True,
                            "kind": "interval",
                            "timezone": "UTC",
                            "every_minutes": 60,
                            "days": ["all"],
                            "next_run_at": "2026-12-07T10:00:00+00:00",
                        }
                    ],
                },
                user_id="alice",
                db_path=db_path,
            )

            base = dt.datetime(2026, 12, 7, 10, 0, 0, tzinfo=dt.timezone.utc)
            expected_minutes = [5, 15, 60, 240, 360, 360]
            for idx, exp_min in enumerate(expected_minutes, start=1):
                info = record_schedule_failure("alice", "gold-1h", f"err-{idx}", db_path=db_path, now_utc=base)
                assert info is not None
                self.assertEqual(info["failure_count"], idx)
                self.assertEqual(info["backoff_minutes"], exp_min)
                expected_iso = (base + dt.timedelta(minutes=exp_min)).isoformat(timespec="seconds")
                self.assertEqual(info["backoff_until"], expected_iso)

            update_profile_data({"agent": {"name": "Vega"}}, user_id="alice", db_path=db_path)
            prof = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(prof["schedules"][0]["failure_count"], 6)
            self.assertEqual(prof["schedules"][0]["backoff_until"], "2026-12-07T16:00:00+00:00")

            during_backoff = dt.datetime(2026, 12, 7, 12, 0, 0, tzinfo=dt.timezone.utc)
            self.assertEqual(get_due_schedules(prof, now_utc=during_backoff, user_id="alice", path=db_path), [])
            self.assertEqual(query_due_schedule_users("2026-12-07T12:00:00Z", db_path=db_path), [])

            forced = get_due_schedules(
                prof,
                now_utc=during_backoff,
                force_schedule_id="gold-1h",
                user_id="alice",
                path=db_path,
            )
            self.assertEqual(len(forced), 1)

            after_backoff = dt.datetime(2026, 12, 7, 16, 0, 1, tzinfo=dt.timezone.utc)
            self.assertEqual(len(get_due_schedules(prof, now_utc=after_backoff, user_id="alice", path=db_path)), 1)
            self.assertEqual(query_due_schedule_users("2026-12-07T16:00:01Z", db_path=db_path), ["alice"])

            self.assertTrue(reset_schedule_failure("alice", "gold-1h", db_path=db_path))
            prof_reset = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(prof_reset["schedules"][0]["failure_count"], 0)
            self.assertIsNone(prof_reset["schedules"][0]["backoff_until"])

            record_schedule_failure("alice", "gold-1h", "transient", db_path=db_path, now_utc=base)
            mark_schedules_run(["gold-1h"], ran_at_utc=after_backoff, user_id="alice", path=db_path)
            prof_after_run = load_profile(user_id="alice", db_path=db_path)
            self.assertEqual(prof_after_run["schedules"][0]["failure_count"], 0)
            self.assertIsNone(prof_after_run["schedules"][0]["backoff_until"])

            mutate_profile(
                lambda p: {
                    **p,
                    "schedules": [
                        *p["schedules"],
                        {
                            "id": "one-shot",
                            "label": "One Shot",
                            "enabled": True,
                            "kind": "once",
                            "timezone": "UTC",
                            "run_at": "2026-12-07T17:00:00+00:00",
                            "next_run_at": "2026-12-07T17:00:00+00:00",
                        },
                    ],
                },
                user_id="alice",
                db_path=db_path,
            )
            record_schedule_failure("alice", "one-shot", "once-err", db_path=db_path, now_utc=base)
            mark_schedules_run(["one-shot"], ran_at_utc=after_backoff, user_id="alice", path=db_path)
            prof_once = load_profile(user_id="alice", db_path=db_path)
            once_sched = next(s for s in prof_once["schedules"] if s["id"] == "one-shot")
            self.assertFalse(once_sched["enabled"])
            self.assertIsNone(once_sched["next_run_at"])
            self.assertEqual(once_sched["failure_count"], 0)
            self.assertIsNone(once_sched["backoff_until"])


if __name__ == "__main__":
    unittest.main()
