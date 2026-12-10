---
tags: [kb, architecture, lifecycle, dispatcher, webhook]
---

# Architecture & Execution Lifecycle

## CLI Modes (`run_market_agent.py`)

- `--serve`: `configure_serve_environment()` (`MARKET_AGENT_SERVER_MODE=1`; default `JEV_GUARD_MODE=required`), background `_scheduler_loop`, Uvicorn + Starlette (`0.0.0.0:8000`, `workers=8`, `schedule_seconds=2`, `poll_seconds=0`).
- `--daemon`: Polling + schedule loop (`poll_seconds=2`, `workers=8`, `SIGINT`/`SIGTERM` shutdown).
- `--tick` / `--prompt` / `--add-user` / `--list-users`: One lifecycle pass (`--user`, `--run-schedule`, `--dry-run`, `--session-id`), ad-hoc prompt (`use_user_context` + `evidence_scope`), and SQLite user management.

## Modular DAG & Patch Seams

Strict acyclic DAG: `core -> schemas -> storage/rendering/guards -> tools -> research -> dispatcher` behind facades (`db.py`, `config_store.py`, `email_renderer.py`, `jev_guard.py`, subpackage `__init__.py`). Collaborators resolve via `core.resolve_facade_attr` (`resolve_dispatcher_attr`, `resolve_tool_attr`).

## Harness Lockdown, Routing & Budgets (`dispatcher/`, `research/`)

- `agent_factory.py` (`build_agent`): `create_harness` with `memory=False`, `builtin_plugins=[]`, `skills=False`, `context_manager=False`, `caching=False`, `builtin_tools=[]`, `background_tasks=False`, `session=False` (opt-in); accepts `model_spec`, `thinking_level`, `max_output_tokens`, `tools_override` (default exact 13-tool `ALL_AGENT_TOOLS`).
- `model_router.py` / `model_factory.py`: Routes `fast`/`standard`/`deep` tiers and `thinking_level` (`low`/`medium`/`high`); Gemini uses `GeminiModel(params={"max_output_tokens": ..., "thinking_config": {"thinking_level": ...}})`, `effort="auto"`.
- `ExecutionBudgetHook.for_tier` (`config.py`): Tier 1 `10/20/3/2/1`; Tier 2 `18/24/3/2/1` (model/tool/web_search/send_attempts/send_successes; `web_search=0` when disallowed).

## Tick Lifecycle & 3-Tier Execution (`tick_runner`, `tick_triage`, `tick_research`, `research/`)

1. `tick_runner` binds `use_user_context`, `evidence_scope`, `use_dry_run`; `fetch_and_screen_inbox` (`tools/inbound_mail.py`) attaches `guard_metadata` (or `quarantine`/`defer`/`untrusted_review`); `tick_triage.aggregate_triage_meta` aggregates email triage scores.
2. **Tier 0 (zero-LLM):** auto-replies/empty bodies, quick commands (`PAUSE`/`STOP`/`UNSUBSCRIBE`, `RESUME`/`START`, `STATUS`, `SCHEDULES`, `HELP`), inbound cooldown (`5/hr`, `20/day`, `1/hr` reply), onboarding intro.
3. **Routed LLM tick (`tick_research.execute_routed_tick`):** honors `SCHEDULE_LEAD_TIME_SECONDS` wait, `_callable_accepts_kwarg` kwarg shim, `mark_schedules_run`, failure backoff; `route_tick` dispatches:
   - **Tier 0b (`alert_only`):** `prefetch_research_bundle` + `evaluate_alert_triggers` (numeric + Jev catalysts); escalates to Tier 1 only when triggered.
   - **Tier 1:** single-pass `Limits(turns=4, total_tokens=18000)`; `untrusted_review` pins `fast`/`low`/Tier 1 without `web_search`.
   - **Tier 2 (`>8` tickers, `>5` topics+feeds, `>12` total, or `triage_deep_research>=0.7`):** `<=4` raw `strands.Agent` workers (`MAX_DEPTH=1`, `tools=[]`, `Limits(turns=3, total_tokens=6500)`, `SpecialistDigest`) + synth `Limits(turns=18, total_tokens=max(12000, 48000-worker_tokens))`.
   - **Fallbacks:** `_invoke_with_fallback` + `step_down_selection` steps down on retryable errors (`404`/`429`/`500`/`503`/throttle/timeout/connection) with `thinking_level="low"`; failed workers degrade to bounded raw slices.

## `MultiUserDispatcher` (`pool.py`) & Webhook (`webhook_server.py`)

- `MultiUserDispatcher`: Locked `ThreadPoolExecutor` coalescing queued webhook email IDs > inbox poll > schedule ticks per user; `shutdown()` sets `_closed=True` + `_stop_event.set()`.
- `create_webhook_app`: `GET /health`; `POST /webhooks/resend` (256 KB `413`, UTF-8/Svix `400`, HMAC-SHA256, dedup, auto-reply filter, async `dispatch_user`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Modules & Tools](modules-and-tools.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
