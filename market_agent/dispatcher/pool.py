from __future__ import annotations

import datetime as dt
import inspect
import threading
import traceback
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from typing import Any, Callable

from market_agent.config_store import load_profile
from market_agent.core import DEFAULT_USER_ID
from market_agent.db import (
    init_db,
    list_users,
    normalize_user_id,
    query_due_schedule_users,
)
from market_agent.dispatcher.config import (
    _AGENT_EXECUTION_ERRORS,
    resolve_dispatcher_attr,
)
from market_agent.dispatcher.tick_runner import run_user_tick


def _callable_accepts_kwarg(fn: Callable[..., Any], kwarg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    accepted_kinds = (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == kwarg_name and param.kind in accepted_kinds:
            return True
    return False


def _is_schedule_reason(reason: str, skip_inbox_poll: bool, clean_emails: list[str]) -> bool:
    return (
        reason in {"schedule", "onboarding"}
        or reason.startswith("schedule")
        or (skip_inbox_poll and not clean_emails)
    )


class MultiUserDispatcher:
    def __init__(
        self,
        *,
        max_workers: int = 8,
        worker_fn: Callable[..., bool] | None = None,
    ) -> None:
        self._pool = ThreadPoolExecutor(
            max_workers=max(1, max_workers),
            thread_name_prefix="agent-worker",
        )
        default_worker = resolve_dispatcher_attr("run_user_tick", run_user_tick)
        self._worker_fn = worker_fn or default_worker
        self._worker_accepts_stop_event = _callable_accepts_kwarg(self._worker_fn, "stop_event")
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._in_flight: set[str] = set()
        self._pending_poll: set[str] = set()
        self._pending_schedule: set[str] = set()
        self._pending_email_ids: dict[str, list[str]] = {}
        self._futures: set[Future[Any]] = set()
        self._closed = False

    def in_flight_users(self) -> list[str]:
        with self._lock:
            return sorted(self._in_flight)

    def _discard_future(self, fut: Future[Any]) -> None:
        with self._lock:
            self._futures.discard(fut)

    def _queue_pending(
        self,
        uid: str,
        reason: str,
        clean_emails: list[str],
        skip_inbox_poll: bool,
    ) -> None:
        if clean_emails:
            bucket = self._pending_email_ids.setdefault(uid, [])
            for eid in clean_emails:
                if eid not in bucket:
                    bucket.append(eid)
        if not skip_inbox_poll:
            self._pending_poll.add(uid)
        if _is_schedule_reason(reason, skip_inbox_poll, clean_emails):
            self._pending_schedule.add(uid)

    def dispatch_user(
        self,
        user_id: str,
        *,
        reason: str = "tick",
        email_ids: list[str] | None = None,
        skip_inbox_poll: bool = False,
    ) -> bool:
        uid = normalize_user_id(user_id)
        clean_emails = [eid.strip() for eid in (email_ids or []) if isinstance(eid, str) and eid.strip()]

        with self._lock:
            if self._closed:
                return False
            if uid in self._in_flight:
                self._queue_pending(uid, reason, clean_emails, skip_inbox_poll)
                return False

            self._in_flight.add(uid)
            try:
                fut = self._pool.submit(
                    self._run_worker,
                    uid,
                    reason,
                    clean_emails or None,
                    skip_inbox_poll,
                )
            except RuntimeError:
                self._in_flight.discard(uid)
                return False
            self._futures.add(fut)

        fut.add_done_callback(self._discard_future)
        return True

    def _pop_followup(self, uid: str) -> tuple[str, list[str] | None, bool] | None:
        with self._lock:
            self._in_flight.discard(uid)
            if self._closed:
                return None
            queued_emails = self._pending_email_ids.pop(uid, None)
            if queued_emails:
                return "queued-webhook", queued_emails, True
            if uid in self._pending_poll:
                self._pending_poll.discard(uid)
                self._pending_schedule.discard(uid)
                return "queued-poll", None, False
            if uid in self._pending_schedule:
                self._pending_schedule.discard(uid)
                return "queued-schedule", None, True
            return None

    def _run_worker(
        self,
        uid: str,
        reason: str,
        email_ids: list[str] | None,
        skip_inbox_poll: bool,
    ) -> None:
        try:
            kwargs: dict[str, Any] = {
                "webhook_email_ids": email_ids,
                "skip_inbox_poll": skip_inbox_poll,
                "quiet_idle": True,
            }
            if self._worker_accepts_stop_event:
                kwargs["stop_event"] = self._stop_event
            acted = self._worker_fn(uid, **kwargs)
            if acted:
                now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                print(f"[dispatcher:{uid}] Completed active cycle ({reason}) at {now_iso}.")
        except _AGENT_EXECUTION_ERRORS as exc:
            now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            print(f"[dispatcher:{uid}] Error during {reason} at {now_iso}: {exc}")
            traceback.print_exc()
        finally:
            followup = self._pop_followup(uid)
            if followup is not None:
                followup_reason, followup_emails, followup_skip_poll = followup
                self.dispatch_user(
                    uid,
                    reason=followup_reason,
                    email_ids=followup_emails,
                    skip_inbox_poll=followup_skip_poll,
                )

    def dispatch_due_users(self, *, check_inbox_all: bool = False) -> list[str]:
        init_db()
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        users = list_users()
        if not users:
            load_profile(user_id=DEFAULT_USER_ID)
            users = list_users()

        due_schedule_uids = set(query_due_schedule_users(now_iso))
        dispatched: list[str] = []

        for user in users:
            uid = user["user_id"]
            needs_intro = (not user["onboarding_completed"]) and (not user["intro_sent_at"])
            has_due_schedule = uid in due_schedule_uids
            if not (check_inbox_all or needs_intro or has_due_schedule):
                continue
            reason = "schedule" if has_due_schedule else ("onboarding" if needs_intro else "poll")
            if self.dispatch_user(uid, reason=reason, skip_inbox_poll=not check_inbox_all):
                dispatched.append(uid)

        return dispatched

    def _drain_pending_futures(self) -> None:
        while True:
            with self._lock:
                for fut in [f for f in self._futures if f.done()]:
                    self._futures.discard(fut)
                pending = list(self._futures)
            if not pending:
                return
            wait_futures(pending)

    def shutdown(self, *, wait: bool = True) -> None:
        with self._lock:
            self._closed = True
            self._stop_event.set()
            self._pending_poll.clear()
            self._pending_schedule.clear()
            self._pending_email_ids.clear()
        if wait:
            self._drain_pending_futures()
        self._pool.shutdown(wait=wait)


__all__ = [
    "MultiUserDispatcher",
    "_callable_accepts_kwarg",
]
