---
tags: [kb, architecture, lifecycle, dispatcher, webhook]
---

# Architecture & Execution Lifecycle

## CLI Modes (`run_market_agent.py`)

- `--serve`: `configure_serve_environment()` (`MARKET_AGENT_SERVER_MODE=1`; default `JEV_GUARD_MODE=required`), background `_scheduler_loop`, Uvicorn + Starlette (`0.0.0.0:8000`, `workers=8`, `schedule_seconds=2`, `poll_seconds=0`).
- `--daemon`: Polling + schedule loop (`poll_seconds=2`, `workers=8`, `SIGINT`/`SIGTERM` shutdown).
- `--tick`: One lifecycle pass for `--user` (or all users); `--run-schedule`, `--dry-run`, `--session-id`.
- `--prompt`: Ad-hoc prompt for `--user` (`'default'`) in `use_user_context` + `evidence_scope`.
- `--add-user` / `--list-users`: Validated SQLite user creation (`--email`, `--reply-to`, `--timezone`) and listing.

## Modular DAG & Patch Seams

Bounded-context subpackages (`core/`, `schemas/`, `storage/`, `rendering/`, `guards/`, `tools/`, `dispatcher/`) back backward-compatible facades (`db.py`, `config_store.py`, `email_renderer.py`, `jev_guard.py`, subpackage `__init__.py`). Submodules resolve monkeypatched collaborators via `core.resolve_facade_attr` (`resolve_dispatcher_attr`, `resolve_tool_attr`).

## Harness Lockdown & Budgets (`market_agent/dispatcher/`)

- `agent_factory.py` (`build_agent`): `create_harness` with `memory=False`, `builtin_plugins=[]`, `skills=False`, `context_manager=False`, `caching=False`, `builtin_tools=[]`, `background_tasks=False`, `session=False` (`use_session=True` opt-in).
- `_build_model_config`: Gemini (`google/gemini-3.5-flash-lite`) uses `GeminiModel(params={"max_output_tokens": 4096, "thinking_config": {"thinking_level": "low"}})`, `effort="auto"`; non-Gemini passes `effort="low"`. Asserts exact 13-tool `ALL_AGENT_TOOLS`.
- `ExecutionBudgetHook` (`config.py`): `max_model_calls=10`, `max_tool_calls=20`, `max_web_search_calls=3`, `max_send_email_attempts=2`, `max_send_email_successes=1` (`sent`/`preview_saved`).

## Tick Lifecycle & Fast Paths (`tick_runner`, `tick_triage`, `commands`, `reply_parser`)

1. Bind `use_user_context(uid)`, `evidence_scope()`, `use_dry_run(...)` with `TickContext`.
2. `fetch_and_screen_inbox`: `quarantine` marks `quarantined`; `defer` retries next tick; `untrusted_review` sets `use_untrusted_review(True)` (disables `web_search`).
3. Zero-LLM fast paths before Gemini:
   - Auto-replies/empty bodies → mark `processed`, skip LLM.
   - Single-token quick commands (`PAUSE`/`STOP`/`UNSUBSCRIBE`, `RESUME`/`START`, `STATUS`, `SCHEDULES`, `HELP`) after `reply_parser.py` strips HTML/quotes/signatures → mutate schedules if needed, reply via `render_command_reply` + `send_deterministic_email`, mark `processed`.
   - Inbound quota exceeded (`5/hr`, `20/day`) → debounced `1/hr` `render_cooldown_email`, mark `processed`.
   - Unonboarded user with no unread mail & no `intro_sent_at` → `render_onboarding_email` + `send_deterministic_email` + record `intro_sent_at`.
4. LLM tick binds `use_prefetched_inbox`, `use_untrusted_review`, `use_scheduled_for(slot_iso)`. Early schedule triggers wait via `stop_event.wait(delay)` up to `SCHEDULE_LEAD_TIME_SECONDS`. Post-tick marks `processed`, calls `mark_schedules_run` + `reset_schedule_failure` (or `record_schedule_failure` on `_AGENT_EXECUTION_ERRORS`).

## `MultiUserDispatcher` (`pool.py`) & Webhook (`webhook_server.py`)

- `MultiUserDispatcher`: `ThreadPoolExecutor` with locked `_in_flight`/`_futures`, coalescing `_pending_email_ids` > `_pending_poll` > `_pending_schedule`; `shutdown()` sets `_closed=True` + `_stop_event.set()` first.
- `create_webhook_app`: `GET /health` (`{"status": "ok", "in_flight_count": N}`); `POST /webhooks/resend` enforces 256 KB cap (`413`), UTF-8/Svix headers (`400`), HMAC-SHA256, Pydantic, `record_webhook_event` dedup, `is_auto_reply_headers`, `resolve_user_for_inbound`, async `dispatch_user`.

## Related

- [Knowledge Base Index](INDEX.md)
- [Modules & Tools](modules-and-tools.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
