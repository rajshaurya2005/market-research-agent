---
tags: [kb, architecture, lifecycle, dispatcher, webhook]
---

# Architecture & Execution Lifecycle

## CLI Modes (`run_market_agent.py`)

- `--serve`: `configure_serve_environment()` (`MARKET_AGENT_SERVER_MODE=1`, `JEV_GUARD_MODE=required`), background `_scheduler_loop`, Uvicorn + Starlette (`0.0.0.0:8000`, `workers=8`, `schedule_seconds=2`, `poll_seconds=0`).
- `--daemon`: Polling + schedule loop (`poll_seconds=2`, `workers=8`, `SIGINT`/`SIGTERM`).
- `--tick` / `--prompt` / `--add-user` / `--list-users`: Single pass (`--user`, `--run-schedule`, `--dry-run`, `--session-id`), ad-hoc prompt (`use_user_context` + `evidence_scope`), SQLite user admin.

## Modular DAG & Patch Seams

Strict acyclic DAG: `core -> schemas -> storage/rendering/guards -> tools -> research -> dispatcher` behind facades (`db.py`, `config_store.py`, `email_renderer.py`, `jev_guard.py`, subpackage `__init__.py`). Collaborators resolve via `core.resolve_facade_attr` (`resolve_dispatcher_attr`, `resolve_tool_attr`).

## Harness Lockdown, Routing & Budgets (`dispatcher/`, `research/`)

- `agent_factory.py` (`build_agent`): Locked-down `create_harness` (`memory=False`, `builtin_plugins=[]`, `skills=False`, `context_manager=False`, `caching=False`, `builtin_tools=[]`, `background_tasks=False`, `session=False` opt-in); accepts `Model | ModelRouter | str`, `thinking_level`, `max_output_tokens`, `tools_override` (13 `ALL_AGENT_TOOLS`), passing built `Model` + `effort="auto"`.
- `model_router` / `model_factory` / `model_providers`: Routes `fast`/`standard`/`deep` tiers across 12 lazy Strands providers (`google`/`gemini`, `anthropic`, `openai`, `openai_chat`, `bedrock`, `bedrock-mantle`, `litellm`, `ollama`, `mistral`, `llamacpp`, `llamaapi`, `writer`) with per-provider thinking mapping and `MARKET_AGENT_{LLM_API_KEY,BASE_URL,TEMPERATURE}` overrides.
- `ExecutionBudgetHook.for_tier`: Tier 1 `10/20/3/2/1`; Tier 2 `18/24/3/2/1` (model/tool/web_search/send_attempts/send_successes; `web_search=0` if disallowed).

## Tick Lifecycle & 3-Tier Execution (`tick_runner`, `tick_triage`, `tick_research`, `research/`)

1. `tick_runner` binds `use_user_context`, `evidence_scope`, `use_dry_run`; `fetch_and_screen_inbox` attaches `guard_metadata` (or `quarantine`/`defer`/`untrusted_review`); `aggregate_triage_meta` aggregates triage scores.
2. **Tier 0 (zero-LLM):** auto-replies/empty bodies, quick commands (`PAUSE`/`STOP`/`UNSUBSCRIBE`, `RESUME`/`START`, `STATUS`, `SCHEDULES`, `HELP`), cooldown (`5/hr`, `20/day`, `1/hr` reply), onboarding intro.
3. **Routed tick (`tick_research.execute_routed_tick`):** honors `SCHEDULE_LEAD_TIME_SECONDS`, `_callable_accepts_kwarg`, `mark_schedules_run`, failure backoff; `route_tick` dispatches:
   - **Tier 0b (`alert_only`):** `prefetch_research_bundle` + `evaluate_alert_triggers`; escalates to Tier 1 if triggered.
   - **Tier 1:** single-pass `Limits(4, 18000)`; `untrusted_review` pins `fast`/`low`/Tier 1 without `web_search`.
   - **Tier 2 (`>8` tickers, `>5` topics+feeds, `>12` total, or `triage_deep_research>=0.7`):** `<=4` `strands.Agent` workers (`MAX_DEPTH=1`, `tools=[]`, `Limits(3, 6500)`, `SpecialistDigest`) + synth `Limits(18, max(12000, 48000-worker_tokens))`.
   - **Fallbacks (`model_errors`):** `_invoke_with_fallback` unwraps `EventLoopException` (depth 4) and steps down on retryable codes (`404`/`429`/`500`/`502`/`503`/`504`/`529`), AWS codes, throttles, and network/SDK errors (`thinking_level="low"`); failed workers degrade to raw slices.

## `MultiUserDispatcher` (`pool.py`) & Webhook (`webhook_server.py`)

- `MultiUserDispatcher`: Locked `ThreadPoolExecutor` coalescing webhook IDs > inbox poll > schedule ticks per user; `shutdown()` sets `_closed=True` + `_stop_event.set()`.
- `create_webhook_app`: `GET /health`; `POST /webhooks/resend` (256 KB `413`, UTF-8/Svix `400`, HMAC-SHA256, dedup, auto-reply filter, async `dispatch_user`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Modules & Tools](modules-and-tools.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
