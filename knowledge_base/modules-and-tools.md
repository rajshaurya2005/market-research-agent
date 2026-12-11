---
tags: [kb, modules, tools, apis]
---

# Modules & Tools

## Subpackage & Facade Map

| Path | Responsibility |
| --- | --- |
| `run_market_agent.py` | CLI (`--serve`, `--daemon`, `--tick`, `--prompt`, `--add-user`, `--list-users`); `configure_serve_environment()`. |
| `market_agent/__init__.py` | Public facade: exact 57 `__all__` exports across `config_store`, `db`, `jev_guard`, `scheduler`, `tools`. |
| `market_agent/core/` | `constants.py` (quotas/limits/backoff), `mail_headers.py`, `time_utils.py`, `resolve_facade_attr` patch seam. |
| `market_agent/schemas/` | Pydantic v2 (`extra="forbid"`, except `ResendWebhook*` `extra="ignore"`): `inputs`, `profile`, `schedule`, `validators`, `research` (`AlertThresholds`, `SpecialistDigest`, `ModelSelection`, `PrefetchBundle`, `RouteDecision`, `AlertCheckResult`, `MapReduceResult`). |
| `market_agent/storage/` | SQLite WAL DAG (`connection`, `migrations`, `users`, `events`, `schedules`, `schedule_codec`, `profiles`, `profile_rules`) behind `db.py` & `config_store.py`. |
| `market_agent/rendering/` | Inline-CSS HTML renderer (`styles`, `sanitizer`, `formatters`, `structured`, `command_replies`, `templates`) behind `email_renderer.py`. |
| `market_agent/guards/` | TypeSafe `jev-1.14.0` + deterministic screening (`client`, `questions`, `evidence`, `mutation_fields`, `scanners`, `content_screeners`, `screeners`) behind `jev_guard.py`. |
| `market_agent/tools/` | Exact 13 `@tool`s (`profile_schedules`, `market_data`, `news`, `search`, `outbound_mail`, `inbound_mail`) + `schedule_helpers`, `context`, `mail_delivery`, `inbound_filters`, `threading_utils`. |
| `market_agent/research/` | 3-tier & multi-provider orchestration: `model_errors`, `model_providers`, `model_factory` (`build_model`, `build_gemini_model`), `model_router`, `router`, `prefetch`, `alerts`, `map_reduce`. |
| `market_agent/dispatcher/` | Harness lockdown, 3-tier execution & pool: `config` (`ExecutionBudgetHook.for_tier`), `agent_factory`, `reply_parser`, `commands`, `tick_triage` (`aggregate_triage_meta`), `tick_research` (`execute_routed_tick`, `_callable_accepts_kwarg`), `tick_runner`, `pool`. |
| `market_agent/{net_safety,scheduler,webhook_server}.py` | SSRF/1 MB byte-cap/`SpotMetalCode`; `zoneinfo` scheduler; Starlette `/health` & Svix `/webhooks/resend`. |

## Tool Registry (`ALL_AGENT_TOOLS`, Exact 13)

- **Profile & Schedule (5, `tools/profile_schedules.py` + `schedule_helpers.py`):** `read_profile`, `update_profile`, `remove_from_profile`, `upsert_schedule` (supports `alert_only`, `alert_thresholds`), `remove_schedule`
- **Research (5, `tools/{market_data,news,search}.py`):** `get_market_snapshot`, `get_topic_news`, `get_ticker_news`, `get_crypto_pulse`, `web_search`
- **Mail & Inbox (3, `tools/{outbound_mail,inbound_mail}.py`):** `send_email` (structured `OutboundEmailContent` only—no `to_email`/`reply_to`/`dry_run`/`html_body`), `check_inbox` (`inbound_mail.py` attaches `guard_metadata`), `mark_emails_processed`

## Patch Seams, ContextVars & Locks

- **Patch Seam:** `core.resolve_facade_attr` (`resolve_tool_attr`, `resolve_dispatcher_attr`) honors `unittest.mock.patch` on facades.
- **ContextVars:** `use_user_context` (`storage/connection.py`); `evidence_scope` + `_EVIDENCE_LOCK` (`guards/evidence.py`); `use_dry_run`, `use_scheduled_for`, `use_prefetched_inbox`, `use_untrusted_review` (`tools/context.py`).
- **Locks:** `_YFINANCE_LOCK`, `_RESEND_LOCK` (`tools/context.py`), `_CLIENT_LOCK` (`guards/client.py`), `_INIT_LOCK` & per-user `get_user_lock` (`RLock`, `storage/connection.py`).

## External APIs

- **Equities/News:** `yfinance`; **Spot Metals:** `api.gold-api.com/price/{XAU,XAG,XPT,XPD,HG}`; **Crypto:** CoinGecko (optional `COINGECKO_API_KEY`); **RSS:** `feedparser` over `safe_fetch_bytes` (HTTPS, 1 MB cap); **Email/Webhooks:** Resend (`resend>=2.56.3`, Svix); **Search:** Tavily (12s timeout); **Safety:** TypeSafe (`jev-1.14.0`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
