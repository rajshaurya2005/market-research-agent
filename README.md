# Market Research Agent

`market-research-agent` is a multi-user, config-driven personal financial research agent built with **Strands Harness** (provider-agnostic across Google Gemini, Anthropic, OpenAI/Chat-compatible gateways, AWS Bedrock/Mantle, LiteLLM, Ollama, Mistral, llama.cpp, Llama API, and Writer; default `google/gemini-3.5-flash-lite`), **Resend**, **SQLite (WAL)**, **Tavily**, and **TypeSafe AI (Jev)** guardrails.

Zero tickers, RSS feeds, or schedules are hardcoded in source files. Each user gets an isolated profile, watchlist, strategy, deterministic timer configuration, and single-thread email state stored in `data/agent.db`.

## Key Features & Layout

- **Modular architecture:** Bounded-context packages under `market_agent/` (`core/`, `schemas/`, `storage/`, `rendering/`, `guards/`, `tools/`, `research/`, `dispatcher/`), backward-compatible facades (`db.py`, `config_store.py`, `email_renderer.py`, `jev_guard.py`), and slimmed `net_safety.py`, `scheduler.py`, `webhook_server.py`, and `run_market_agent.py`.
- **3-tier research scaling & provider-agnostic routing:** Live Tier 0 zero-LLM fast paths (`PAUSE`/`STOP`/`UNSUBSCRIBE`, `RESUME`/`START`, `STATUS`, `SCHEDULES`, `HELP`, auto-replies, onboarding), Tier 0b `alert_only` threshold/catalyst evaluation, Tier 1 single-pass research, and Tier 2 `<=4` parallel map-reduce workers wired end-to-end via `dispatcher/tick_research.py` (`execute_routed_tick`) and `market_agent/research/` with dynamic `fast`/`standard`/`deep` cross-provider model & thinking-effort routing and provider-agnostic retry fallback.
- **Per-user isolation:** SQLite WAL storage (`users`, `schedules`, `processed_emails`, `rate_limit_events`, `webhook_events`) with strict sender/recipient matching and single-thread RFC 5322 HTML briefings + local dry-run previews.
- **Layered security:** SSRF-safe HTTPS fetching (1 MB cap), XSS/tag/URI validation, TypeSafe Jev inbound/triage/search/catalyst/mutation/outbound screening, execution budgets, `MARKET_AGENT_ALLOWED_MODELS` allowlist, and per-user rate limits.
- **Flexible execution:** Starlette/Uvicorn webhook server (`--serve`), polling daemon (`--daemon`), one-shot ticks (`--tick`), and ad-hoc prompts (`--prompt`).

## Setup & Prerequisites

- Python `>=3.14` and [`uv`](https://docs.astral.sh/uv/)

```bash
git clone https://github.com/rajshaurya2005/market-research-agent.git
cd market-research-agent
uv sync
# Optional LLM provider extras (install only what you use):
# uv sync --extra anthropic | openai | litellm | ollama | mistral | all-providers
cp .env.example .env
```

## Environment Variables (`.env`)

Copy [`.env.example`](.env.example) to `.env` (gitignored) and populate your credentials. Full table in [`knowledge_base/operations-and-tests.md`](knowledge_base/operations-and-tests.md).

| Variable | Required | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY` | Default provider | Gemini API key (`google/gemini-3.5-flash-lite` default; or set provider key for chosen `MARKET_AGENT_MODEL`) |
| `MARKET_AGENT_MODEL` | Optional | `<provider>/<model_id>` (`google`, `gemini`, `anthropic`, `openai`, `openai-chat`, `bedrock`, `bedrock-mantle`, `litellm`, `ollama`, `mistral`, `llamacpp`, `llamaapi`, `writer`) |
| `MARKET_AGENT_LLM_API_KEY` / `BASE_URL` / `TEMPERATURE` | Optional | Universal LLM API key, endpoint/gateway base URL, and temperature overrides |
| `RESEND_API_KEY` | Yes (live mail) | Resend outbound/inbound email API key |
| `EMAIL_FROM` | Recommended | Verified sender (default `onboarding@resend.dev`) |
| `EMAIL_REPLY_TO` | Recommended | Inbound Reply-To address/base domain |
| `RESEND_WEBHOOK_SECRET` | `--serve` | Svix HMAC-SHA256 signing secret |
| `TYPESAFE_API_KEY` | Optional (`required` in `--serve`) | TypeSafe AI Jev guardrail key |
| `TAVILY_API_KEY` | Optional | Tavily key (`tvly-...`) for `web_search` |
| `MARKET_AGENT_MODEL_{FAST,STANDARD,DEEP}` | Optional | Tier model overrides (default: `MARKET_AGENT_MODEL`) |
| `MARKET_AGENT_ALLOWED_MODELS` | Optional | Comma-separated model allowlist |
| `MARKET_AGENT_DRY_RUN` | Optional | `1`/`true`/`yes` saves local previews under `data/previews/` |

## CLI Quickstart

```bash
# Add and inspect users
uv run python -u run_market_agent.py --add-user alice --email alice@example.com --timezone America/New_York
uv run python -u run_market_agent.py --list-users

# Polling daemon or webhook server + scheduler
uv run python -u run_market_agent.py --daemon --poll-seconds 2 --workers 8
uv run python -u run_market_agent.py --serve --host 0.0.0.0 --port 8000 --workers 8

# Single tick or forced schedule (add --dry-run for local HTML preview)
uv run python -u run_market_agent.py --tick --user default
uv run python -u run_market_agent.py --tick --user default --run-schedule gold-2h --dry-run
```

## Verification & Tests

Run the 201-test suite across 13 test modules (plus shared fixtures in `tests/helpers.py`) with zero live API keys:

```bash
uv run python -m compileall -q market_agent run_market_agent.py tests
uv run python -m unittest discover -s tests -v
```

## Documentation, Agents & License

- **Coding-Agent Entrypoint:** [`AGENTS.md`](AGENTS.md)
- **Modular Knowledge Base:** [`knowledge_base/INDEX.md`](knowledge_base/INDEX.md)
- **Orchestration & Sub-Agents:** [`.agents/rules/agent-orchestration.md`](.agents/rules/agent-orchestration.md) and [`.agents/agents/`](.agents/agents/)
- **License:** MIT — see [`LICENSE`](LICENSE)
