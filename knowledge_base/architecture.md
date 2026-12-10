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
- `ExecutionBudgetHook` (`config.py`): `max_model_calls=10`, `max_tool_calls=20`, `max_web_search_calls=3`, `max_send_email_attempts=2`, `max_send_email_successes=1`.

## Tick Lifecycle & `research/` 3-Tier Primitives (`tick_runner`, `tick_triage`, `research/`)

1. `tick_runner` binds `use_user_context`, `evidence_scope`, `use_dry_run`; `fetch_and_screen_inbox` (`quarantine`, `defer`, or `untrusted_review`).
2. **Tier 0 (zero-LLM, live):** auto-replies/empty bodies, quick commands (`PAUSE`/`STOP`/`UNSUBSCRIBE`, `RESUME`/`START`, `STATUS`, `SCHEDULES`, `HELP`), inbound cooldown (`5/hr`, `20/day`, `1/hr` reply), and onboarding intro.
3. **LLM tick (current):** `tick_runner` runs single-pass `build_agent`, honoring `SCHEDULE_LEAD_TIME_SECONDS` wait, `mark_schedules_run`, and failure backoff.
4. **Tier 0b/1/2 primitives (`research/`, `tick_runner` wiring pending Wave 3A):**
   - `route_tick`: selects `tier_0b` (`alert_only` schedules), `tier_1` (single-pass; untrusted mail pins `fast`/`low`/Tier 1, no `web_search`), or `tier_2` (`>8` tickers, `>5` topics+feeds, `>12` total, or `triage_deep_research>=0.7`).
   - Tier 0b (`prefetch.py`, `alerts.py`): `prefetch_research_bundle` + `evaluate_alert_triggers` (numeric + Jev catalysts).
   - Tier 2 (`map_reduce.py`): `<=4` raw `strands.Agent` workers (`MAX_DEPTH=1`, `tools=[]`, `Limits(turns=3, total_tokens=6500)`, `SpecialistDigest`) + `compute_synth_token_budget` (`max(12000, 48000-worker_tokens)`).
   - **Fallbacks:** `step_down_selection` steps down on retryable errors (`404`/`429`/`500`/`503`/throttle/timeout/connection) with `thinking_level="low"`; failed workers degrade to bounded raw slices.

## `MultiUserDispatcher` (`pool.py`) & Webhook (`webhook_server.py`)

- `MultiUserDispatcher`: Locked `ThreadPoolExecutor` coalescing `_pending_email_ids` > `_pending_poll` > `_pending_schedule`; `shutdown()` sets `_closed=True` + `_stop_event.set()`.
- `create_webhook_app`: `GET /health`; `POST /webhooks/resend` (256 KB `413`, UTF-8/Svix `400`, HMAC-SHA256, dedup, auto-reply filter, async `dispatch_user`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Modules & Tools](modules-and-tools.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
