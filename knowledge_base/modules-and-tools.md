---
tags: [kb, modules, tools, apis]
---

# Modules & Tools

## Subpackage & Facade Map

| Path | Responsibility |
| --- | --- |
| `run_market_agent.py` | Slimmed CLI (`--serve`, `--daemon`, `--tick`, `--prompt`, `--add-user`, `--list-users`); `configure_serve_environment()`. |
| `market_agent/__init__.py` | Public package facade: 57 `__all__` exports across `config_store`, `db`, `jev_guard`, `scheduler`, `tools`. |
| `market_agent/core/` | Shared primitives: `constants.py` (quotas/limits/backoff), `mail_headers.py`, `time_utils.py`, and `resolve_facade_attr` patch seam (`__init__.py`). |
| `market_agent/schemas/` | Pydantic v2 contracts (`extra="forbid"`, except `ResendWebhook*` `extra="ignore"`): `inputs.py`, `profile.py`, `schedule.py`, `validators.py`. |
| `market_agent/storage/` | SQLite WAL DAG (`connection`, `migrations`, `users`, `events`, `schedules`, `schedule_codec`, `profiles`, `profile_rules`) behind facades `db.py` & `config_store.py`. |
| `market_agent/rendering/` | Inline-CSS HTML renderer & validator (`styles`, `sanitizer`, `formatters`, `structured`, `command_replies`, `templates`) behind facade `email_renderer.py`. |
| `market_agent/guards/` | TypeSafe `jev-1.14.0` + deterministic screening (`client`, `questions`, `evidence`, `mutation_fields`, `scanners`, `content_screeners`, `screeners`) behind facade `jev_guard.py`. |
| `market_agent/tools/` | Exact 13 `@tool`s (`profile_schedules`, `market_data`, `news`, `search`, `outbound_mail`, `inbound_mail`) + `context`, `mail_delivery`, `inbound_filters`, `threading_utils`. |
| `market_agent/dispatcher/` | Harness lockdown & execution pool: `config`, `agent_factory`, `reply_parser`, `commands`, `tick_triage`, `tick_runner`, `pool`. |
| `market_agent/net_safety.py` | Slimmed SSRF, DNS/IPv6, redirect-hop, 1 MB byte-cap, and `SpotMetalCode` guards. |
| `market_agent/scheduler.py` | Slimmed `zoneinfo` deterministic timer math, lead-time lookup, anti-double-fire anchor. |
| `market_agent/webhook_server.py` | Slimmed Starlette `GET /health` and Svix-verified `POST /webhooks/resend`. |

## Tool Registry (`ALL_AGENT_TOOLS`, Exact 13)

- **Profile & Schedule (5, `tools/profile_schedules.py`):** `read_profile`, `update_profile`, `remove_from_profile`, `upsert_schedule`, `remove_schedule`
- **Research (5, `tools/{market_data,news,search}.py`):** `get_market_snapshot`, `get_topic_news`, `get_ticker_news`, `get_crypto_pulse`, `web_search`
- **Mail & Inbox (3, `tools/{outbound_mail,inbound_mail}.py`):** `send_email` (structured `OutboundEmailContent` args only—no `to_email`/`reply_to`/`dry_run`/`html_body`), `check_inbox`, `mark_emails_processed`

## Patch Seams, ContextVars & Locks

- **Patch Seam:** `core.resolve_facade_attr(facade, attr, default)` (and wrappers `resolve_tool_attr`, `resolve_dispatcher_attr`) lets subpackage modules honor `unittest.mock.patch` on legacy facades (`db`, `config_store`, `jev_guard`, `tools`, `dispatcher`).
- **ContextVars:**
  - `use_user_context` (`storage/connection.py` via `db.py`) — active `user_id` per thread/task.
  - `evidence_scope` (`guards/evidence.py` via `jev_guard.py`) — per-tick evidence URL/snippet buffer.
  - `use_dry_run`, `use_scheduled_for`, `use_prefetched_inbox`, `use_untrusted_review` (`tools/context.py`) — per-tick flags and cached inbox payload.
- **Locks:** `_YFINANCE_LOCK`, `_RESEND_LOCK` (`tools/context.py`), `_CLIENT_LOCK` (`guards/client.py`), `_INIT_LOCK` & per-user `get_user_lock` (`RLock`, `storage/connection.py`).

## External APIs

- **Equities & News:** `yfinance` (prices, ticker news).
- **Spot Metals:** `https://api.gold-api.com/price/{code}` (`XAU`, `XAG`, `XPT`, `XPD`, `HG`).
- **Crypto:** CoinGecko (`/api/v3/simple/price`, `/api/v3/search/trending`; optional `COINGECKO_API_KEY`).
- **RSS Feeds:** `feedparser` over `safe_fetch_bytes` (HTTPS-only, 1 MB cap).
- **Email & Webhooks:** Resend SDK (`resend>=2.56.3`, Svix verification).
- **Web Search:** Tavily (`TavilyClient` over `requests.Session`, 12s timeout).
- **Safety Screening:** TypeSafe (`typesafe-sdk`, `jev-1.14.0`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Security & Guardrails](security-and-guardrails.md)
