from __future__ import annotations

import argparse
import os
import signal
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import uvicorn
from dotenv import load_dotenv

from market_agent.db import (
    DEFAULT_USER_ID,
    create_user,
    extract_email_address,
    init_db,
    list_users,
    use_user_context,
)
from market_agent.dispatcher import MultiUserDispatcher, build_agent, run_user_tick, session_id_for_user
from market_agent.jev_guard import evidence_scope
from market_agent.webhook_server import create_webhook_app

load_dotenv()


def configure_serve_environment() -> None:
    os.environ["MARKET_AGENT_SERVER_MODE"] = "1"
    if not os.environ.get("JEV_GUARD_MODE", "").strip():
        os.environ["JEV_GUARD_MODE"] = "required"


def _scheduler_loop(
    dispatcher: MultiUserDispatcher,
    stop_event: threading.Event,
    *,
    schedule_seconds: int = 2,
    poll_seconds: int = 0,
) -> None:
    last_poll_at = 0.0
    tick_interval = max(1, schedule_seconds)
    while not stop_event.is_set():
        now_mono = time.monotonic()
        should_poll = poll_seconds > 0 and (now_mono - last_poll_at >= poll_seconds)
        if should_poll:
            last_poll_at = now_mono
        try:
            dispatcher.dispatch_due_users(check_inbox_all=should_poll)
        except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
            print(f"[scheduler] Loop error: {exc}")
        stop_event.wait(timeout=tick_interval)


def run_serve(
    *,
    host: str = "0.0.0.0",
    port: int = 8000,
    workers: int = 8,
    schedule_seconds: int = 2,
    poll_seconds: int = 0,
) -> None:
    configure_serve_environment()
    init_db()
    dispatcher = MultiUserDispatcher(max_workers=workers)
    stop_event = threading.Event()
    sched_thread = threading.Thread(
        target=_scheduler_loop,
        args=(dispatcher, stop_event),
        kwargs={"schedule_seconds": schedule_seconds, "poll_seconds": poll_seconds},
        name="schedule-watcher",
        daemon=True,
    )
    sched_thread.start()
    app = create_webhook_app(dispatcher)
    secret_set = bool(os.getenv("RESEND_WEBHOOK_SECRET", "").strip())
    webhook_status = "configured" if secret_set else "NOT SET (set RESEND_WEBHOOK_SECRET)"
    print(
        f"[serve] Starting multi-user server on http://{host}:{port} "
        f"(workers={workers}, schedule_check={schedule_seconds}s, fallback_poll={poll_seconds}s, "
        f"webhook_secret={webhook_status})."
    )
    print("[serve] Endpoints: GET /health, POST /webhooks/resend")
    try:
        uvicorn.run(app, host=host, port=port, log_level="info")
    finally:
        print("[serve] Shutting down scheduler and worker pool...")
        stop_event.set()
        sched_thread.join(timeout=5)
        dispatcher.shutdown(wait=True)
        print("[serve] Stopped.")


def run_daemon(*, poll_seconds: int = 2, workers: int = 8) -> None:
    init_db()
    dispatcher = MultiUserDispatcher(max_workers=workers)
    stop_event = threading.Event()

    def _handle_signal(signum: int, _frame: object) -> None:
        print(f"\n[daemon] Received {signal.Signals(signum).name}; shutting down cleanly...")
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    print(
        f"[daemon] Started multi-user loop (poll_seconds={poll_seconds}, workers={workers}, "
        f"users={len(list_users())}). Press Ctrl+C to stop."
    )
    try:
        interval = max(1, poll_seconds)
        _scheduler_loop(dispatcher, stop_event, schedule_seconds=interval, poll_seconds=interval)
    finally:
        dispatcher.shutdown(wait=True)
        print("[daemon] Stopped.")


def _validate_email(raw_email: str) -> bool:
    return bool(extract_email_address(raw_email))


def _validate_timezone(tz_name: str) -> bool:
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return False
    return True


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the multi-user personal financial research agent.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--serve", action="store_true", help="Run the unified Resend Webhook server + concurrent multi-user scheduler.")
    group.add_argument("--daemon", action="store_true", help="Run continuously with polling + deterministic timers across all users.")
    group.add_argument("--tick", action="store_true", help="Run one automated lifecycle check for `--user` (or all users if omitted).")
    group.add_argument("--prompt", help="Run an explicit ad-hoc prompt for `--user`.")
    group.add_argument("--add-user", metavar="USER_ID", help="Create or update an isolated user in SQLite.")
    group.add_argument("--list-users", action="store_true", help="List all users stored in SQLite.")

    parser.add_argument("--user", default=None, help="Target user_id (default: 'default' for --prompt; all for --tick).")
    parser.add_argument("--email", default="", help="With --add-user, the user's email address.")
    parser.add_argument("--reply-to", default="", help="With --add-user, optional dedicated Reply-To address.")
    parser.add_argument("--timezone", default="UTC", help="With --add-user, IANA timezone (e.g. Asia/Kolkata).")
    parser.add_argument("--host", default="0.0.0.0", help="Webhook server bind host for --serve (default 0.0.0.0).")
    parser.add_argument("--port", type=int, default=8000, help="Webhook server bind port for --serve (default 8000).")
    parser.add_argument("--workers", type=int, default=8, help="Max concurrent user agent threads (default 8).")
    parser.add_argument("--schedule-seconds", type=int, default=2, help="Seconds between SQLite due-schedule checks in --serve mode (default 2).")
    parser.add_argument("--poll-seconds", type=int, default=None, help="Seconds between Resend inbox polls (default 2 in --daemon; 0/disabled in --serve).")
    parser.add_argument("--run-schedule", default=None, help="With --tick, force-run a specific schedule ID immediately.")
    parser.add_argument("--dry-run", action="store_true", help="Save per-user preview HTML without sending via Resend.")
    parser.add_argument("--session-id", default=None, help="Optional Strands session ID override.")
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535.")
    if args.workers < 1:
        parser.error("--workers must be >= 1.")
    if args.schedule_seconds < 1:
        parser.error("--schedule-seconds must be >= 1.")
    if args.poll_seconds is None:
        return
    if args.poll_seconds < 0:
        parser.error("--poll-seconds must be >= 0.")
    if args.daemon and args.poll_seconds < 1:
        parser.error("--poll-seconds must be >= 1 in --daemon mode.")


def _cmd_add_user(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not args.email:
        parser.error("--add-user requires --email.")
    if not _validate_email(args.email):
        parser.error(f"Invalid --email address '{args.email}'.")
    if args.reply_to and not _validate_email(args.reply_to):
        parser.error(f"Invalid --reply-to address '{args.reply_to}'.")
    if not _validate_timezone(args.timezone):
        parser.error(f"Invalid --timezone '{args.timezone}'.")
    info = create_user(args.add_user, email=args.email, reply_to=args.reply_to, timezone=args.timezone)
    print(f"[users] Saved user '{info['user_id']}' (email={info['email']}, reply_to={info['reply_to']}, timezone={info['timezone']}).")


def _cmd_list_users() -> None:
    users = list_users()
    if not users:
        print("[users] No users configured yet.")
        return
    for user in users:
        status = "active" if user["onboarding_completed"] else ("intro-sent" if user["intro_sent_at"] else "new")
        print(
            f"- {user['user_id']} | email={user['email'] or '-'} | reply_to={user['reply_to'] or '-'} | "
            f"agent={user['agent_name'] or '-'} | tz={user['timezone']} | status={status} | schedules={user['active_schedules']}"
        )


def _cmd_tick(args: argparse.Namespace) -> None:
    target_uids = [args.user] if args.user else ([u["user_id"] for u in list_users()] or [DEFAULT_USER_ID])
    for uid in target_uids:
        run_user_tick(uid, session_id=args.session_id, run_schedule_id=args.run_schedule)


def _cmd_prompt(args: argparse.Namespace) -> None:
    uid = args.user or DEFAULT_USER_ID
    with use_user_context(uid), evidence_scope():
        with build_agent(session_id=session_id_for_user(uid, override=args.session_id)) as agent:
            agent(args.prompt)


def _dispatch_cli_mode(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.add_user:
        _cmd_add_user(parser, args)
        return
    if args.list_users:
        _cmd_list_users()
        return
    if args.serve:
        poll = 0 if args.poll_seconds is None else args.poll_seconds
        run_serve(host=args.host, port=args.port, workers=args.workers, schedule_seconds=args.schedule_seconds, poll_seconds=poll)
        return
    if args.daemon:
        run_daemon(poll_seconds=2 if args.poll_seconds is None else args.poll_seconds, workers=args.workers)
        return
    if args.tick:
        _cmd_tick(args)
        return
    _cmd_prompt(args)


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)
    if args.dry_run:
        os.environ["MARKET_AGENT_DRY_RUN"] = "1"
    if args.serve:
        configure_serve_environment()
    init_db()
    _dispatch_cli_mode(parser, args)


if __name__ == "__main__":
    main()
