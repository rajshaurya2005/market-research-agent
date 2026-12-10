---
tags: [kb, operations, env, gotchas, tests]
---

# Operations, Gotchas & Tests

## Environment Variables (`.env` / [`.env.example`](../.env.example))

- **Core:** `GEMINI_API_KEY`, `RESEND_API_KEY`, `EMAIL_FROM` (`onboarding@resend.dev`), `EMAIL_REPLY_TO`, `TYPESAFE_API_KEY`, `TAVILY_API_KEY`, `RESEND_WEBHOOK_SECRET` (`--serve`).
- **Model Routing (Optional):** `MARKET_AGENT_MODEL` (`google/gemini-3.5-flash-lite`), `MARKET_AGENT_MODEL_FAST`, `MARKET_AGENT_MODEL_STANDARD`, `MARKET_AGENT_MODEL_DEEP` (default: `MARKET_AGENT_MODEL`), `MARKET_AGENT_ALLOWED_MODELS` (CSV allowlist).
- **Runtime/Storage (Optional):** `JEV_GUARD_MODE` (`auto`|`required`|`off`), `MARKET_AGENT_SERVER_MODE` (`1` in `--serve`), `TYPESAFE_MODEL` (`jev-1.14.0`), `AGENT_DB_PATH` (`data/agent.db`), `MARKET_AGENT_DRY_RUN`, `MIN_SCHEDULE_INTERVAL_MINUTES` (`30`), `SCHEDULE_LEAD_TIME_SECONDS` (`60`), `COINGECKO_API_KEY`, `EMAIL_TO`.
- **Scrubbing:** `_SECRET_ENV_VARS` (`guards/scanners.py`) includes `GOOGLE_API_KEY`, the API keys/secrets above, and `AGENT_DB_PATH`.

## Verified Gotchas

- **Resend sandbox:** `onboarding@resend.dev` mails account owner only; multi-user tests use distinct `reply_to` with one verified `email`.
- **Tavily auth:** `~/.tavily/config.json` OAuth fails `TavilyClient` (disabled in `--serve`); set `TAVILY_API_KEY=tvly-...`.
- **Jev calibration:** `jev-1.14.0` misreads nested JSON; send flattened `evidence_lines`, keep `SEARCH_CONTENT_MAX_CHARS=800`.
- **`python-dotenv` stdin:** `load_dotenv()` raises `AssertionError` under heredocs; call `load_dotenv('.env')`.
- **Previews / Restarts / Replay:** Dry-run writes `data/previews/<uid>/last-email.html`; restart `--daemon`/`--serve` after edits; after DB wipe, mark existing Resend IDs `processed` via `mark_email_status`.
- **Transitive deps:** `starlette`, `uvicorn`, `httpx`, `PyYAML`, `google-genai`, `strands`.

## Verification & Test Map (185 Tests, 12 Files + `helpers.py`)

```bash
uv run python -m compileall -q market_agent run_market_agent.py tests
uv run python -m unittest discover -s tests -v
```

Fixtures (`FakeTypeSafeClient`, `TempDbTestCase`, `temp_db`) live in `tests/helpers.py`.

| File | Tests | Scope |
| --- | --- | --- |
| `tests/test_code_quality.py` | 9 | AST style/CC (`<=10`), file/fn caps, nesting (`<=3`), 13 tools/57 exports, 0 cycles |
| `tests/test_core.py` | 11 | `core/{constants,mail_headers,time_utils}`, `resolve_facade_attr` |
| `tests/test_schemas_net.py` | 21 | `schemas/` (incl. `research`), quotas, SSRF/byte caps, `SpotMetalCode` |
| `tests/test_db_scheduler.py` | 13 | SQLite WAL, auth, rate limits, lead-time, backoff |
| `tests/test_jev_guard.py` | 9 | Jev inbound+triage, external+relevance, catalysts, search, mutation, outbound |
| `tests/test_jev_hardening.py` | 12 | Link/secret scrubbing, mutations, defer |
| `tests/test_email_renderer.py` | 25 | XSS/CRLF/tag/URI/link checks, zero-LLM templates |
| `tests/test_webhook_hardening.py` | 17 | 256 KB 413, UTF-8/Svix 400, auto-reply, `/health`, `--serve` |
| `tests/test_tools_hardening.py` | 12 | 13 tools, `alert_only`/`alert_thresholds`, structured `send_email`, `web_search`, locks |
| `tests/test_dispatcher_hardening.py` | 30 | Harness lockdown, `for_tier` budgets, fast paths, `tick_research` 3-tier wiring, `MultiUserDispatcher` |
| `tests/test_research_router_alerts.py` | 13 | `model_router`, `router`, `prefetch`, `alerts` (Tier 0b, untrusted pin) |
| `tests/test_research_map_reduce.py` | 13 | `model_factory`, `map_reduce` workers, URL grounding, step-down, synth budget |

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Data & Scheduler](data-and-scheduler.md)
- [README](../README.md)
