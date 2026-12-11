---
tags: [kb, operations, env, gotchas, tests]
---

# Operations, Gotchas & Tests

## Environment Variables (`.env` / [`.env.example`](../.env.example))

- **Core:** `GEMINI_API_KEY` (default), `RESEND_API_KEY`, `EMAIL_FROM`, `EMAIL_REPLY_TO`, `TYPESAFE_API_KEY`, `TAVILY_API_KEY`, `RESEND_WEBHOOK_SECRET` (`--serve`).
- **Multi-Provider (Optional):** `MARKET_AGENT_MODEL` (`google/gemini-3.5-flash-lite`; 12 providers via `uv sync --extra <anthropic|openai|litellm|ollama|mistral|all-providers>`), `MARKET_AGENT_{LLM_API_KEY,BASE_URL,TEMPERATURE}`, provider keys (`{ANTHROPIC,OPENAI,LITELLM,OLLAMA,MISTRAL}_API_KEY`, `AWS_BEARER_TOKEN_BEDROCK`), `MARKET_AGENT_MODEL_{FAST,STANDARD,DEEP}`, `MARKET_AGENT_ALLOWED_MODELS`.
- **Runtime (Optional):** `JEV_GUARD_MODE` (`auto`|`required`|`off`), `MARKET_AGENT_SERVER_MODE`, `TYPESAFE_MODEL` (`jev-1.14.0`), `AGENT_DB_PATH`, `MARKET_AGENT_DRY_RUN`, `MIN_SCHEDULE_INTERVAL_MINUTES` (`30`), `SCHEDULE_LEAD_TIME_SECONDS` (`60`), `COINGECKO_API_KEY`, `EMAIL_TO`.
- **Scrubbing:** `_SECRET_ENV_VARS` (`guards/scanners.py`) scrubs all LLM/AWS keys, universal key override, core secrets, and `AGENT_DB_PATH`.

## Verified Gotchas

- **Resend sandbox:** `onboarding@resend.dev` mails owner only; multi-user tests use distinct `reply_to` + verified `email`.
- **Tavily auth:** `~/.tavily/config.json` fails `TavilyClient`; set `TAVILY_API_KEY=tvly-...`.
- **Jev calibration:** Send flattened `evidence_lines`; keep `SEARCH_CONTENT_MAX_CHARS=800`.
- **`python-dotenv`:** Call `load_dotenv('.env')` under heredocs.
- **Previews/Restarts/Replay:** Dry-run writes `data/previews/<uid>/last-email.html`; restart daemons after edits; mark old Resend IDs `processed` via `mark_email_status`.
- **Transitive deps:** `starlette`, `uvicorn`, `httpx`, `PyYAML`, `google-genai`, `strands`.

## Verification & Test Map (201 Tests, 13 Files + `helpers.py`)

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
| `tests/test_model_providers.py` | 16 | 12 provider builders, `model_errors`, `FakeStrandsModel` e2e `Agent`/`create_harness`/`run_map_reduce` |

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Data & Scheduler](data-and-scheduler.md)
- [README](../README.md)
