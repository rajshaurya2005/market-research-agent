---
tags: [kb, operations, env, gotchas, tests]
---

# Operations, Gotchas & Tests

## Environment Variables (`.env` / [`.env.example`](../.env.example))

- **Core:** `GEMINI_API_KEY`, `RESEND_API_KEY`, `EMAIL_FROM` (`onboarding@resend.dev`), `EMAIL_REPLY_TO`, `TYPESAFE_API_KEY`, `TAVILY_API_KEY`, `RESEND_WEBHOOK_SECRET` (`--serve`).
- **Optional:** `JEV_GUARD_MODE` (`auto`|`required`|`off`), `MARKET_AGENT_SERVER_MODE` (`1` in `--serve`), `TYPESAFE_MODEL` (`jev-1.14.0`), `MARKET_AGENT_MODEL` (`google/gemini-3.5-flash-lite`), `AGENT_DB_PATH` (`data/agent.db`), `MARKET_AGENT_DRY_RUN`, `MIN_SCHEDULE_INTERVAL_MINUTES` (`30`), `SCHEDULE_LEAD_TIME_SECONDS` (`60`), `COINGECKO_API_KEY`, `EMAIL_TO`.
- **Scrubbing:** `GOOGLE_API_KEY` is also in `_SECRET_ENV_VARS` (`guards/scanners.py` via `jev_guard.py`) with the keys above and `AGENT_DB_PATH`.

## Verified Gotchas

- **Resend sandbox:** `onboarding@resend.dev` sends only to the account owner; multi-user tests need distinct `reply_to` sharing one verified `email` (`users` UNIQUE on `(email, reply_to)` and `reply_to`).
- **Tavily auth:** `tvly login` OAuth token in `~/.tavily/config.json` fails `TavilyClient` (disabled in `--serve`); set `TAVILY_API_KEY=tvly-...` in `.env`.
- **Jev calibration:** `jev-1.14.0` misreads nested JSON; pass flattened `evidence_lines` and keep `SEARCH_CONTENT_MAX_CHARS=800` in `core/constants.py`.
- **`python-dotenv` stdin:** `load_dotenv()` raises `AssertionError` under `python - <<'PY'`; call `load_dotenv('.env')`.
- **Preview path:** Dry-run HTML writes to `data/previews/<uid>/last-email.html`.
- **Daemon restarts:** `--daemon`/`--serve` cache modules and `.env`; restart after edits.
- **Fresh-DB replay:** After wiping `data/agent.db*`, mark existing Resend IDs `processed` via `mark_email_status` first.
- **Transitive deps:** `starlette`, `uvicorn`, `httpx`, `PyYAML`, `google-genai`, `strands` are imported transitively.

## Verification & Test Map (143 Tests, 10 Files + `helpers.py`)

```bash
uv run python -m compileall -q market_agent run_market_agent.py tests
uv run python -m unittest discover -s tests -v
```

Shared fixtures (`FakeTypeSafeClient`, `TempDbTestCase`, `temp_db`) live in `tests/helpers.py`.

| File | Tests | Scope |
| --- | --- | --- |
| `tests/test_code_quality.py` | 9 | AST style/CC (`<=10`), file/fn length, nesting (`<=3`), 13 tools/57 exports, 0 cycles |
| `tests/test_core.py` | 11 | `core/{constants,mail_headers,time_utils}`, `resolve_facade_attr` |
| `tests/test_schemas_net.py` | 19 | `schemas/`, quotas, SSRF/byte caps, `SpotMetalCode` |
| `tests/test_db_scheduler.py` | 13 | SQLite WAL, auth, rate limits, lead-time, backoff |
| `tests/test_jev_guard.py` | 6 | Core Jev inbound/external/search/mutation/outbound gates |
| `tests/test_jev_hardening.py` | 12 | Link/secret scrubbing (`jev_guard` + `guards/`), mutations, defer |
| `tests/test_email_renderer.py` | 25 | XSS/CRLF/tag/URI/link checks, zero-LLM templates |
| `tests/test_webhook_hardening.py` | 17 | 256 KB 413, UTF-8/Svix 400, auto-reply, `/health`, `--serve` |
| `tests/test_tools_hardening.py` | 9 | 13 tools, structured `send_email`, `web_search`, `_YFINANCE_LOCK` |
| `tests/test_dispatcher_hardening.py` | 22 | Harness lockdown, budgets, fast paths, `MultiUserDispatcher` |

## Deferred Work

- **Jev Item 4 (`alert_only` watch mode):** Jev-gated threshold watcher before waking LLM (deferred).

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Data & Scheduler](data-and-scheduler.md)
- [README](../README.md)
