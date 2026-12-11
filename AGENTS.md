# Agent Instructions (`AGENTS.md`)

Multi-user, config-driven financial research agent with 3-tier scaling, provider-agnostic Strands model routing, and single-thread HTML briefings.
Runtime: Python `>=3.14` (`uv`), `strands-harness[gemini]` (12 Strands providers via optional extras; default `google/gemini-3.5-flash-lite`), Resend, SQLite (WAL), TypeSafe Jev (`jev-1.14.0`), Tavily, Starlette/Uvicorn.

## Hard Invariants

- **Python style & standards (`.py`):** ZERO `#` comments, ZERO leading module docstrings (keep concise `@tool` docstrings in `market_agent/tools/*.py`); obey [coding-standards.md](.agents/rules/coding-standards.md).
- **Zero hardcoding:** No tickers, RSS feeds, schedules, or user-specific prompts in code; per-user state lives in `data/agent.db` isolated by `user_id`.
- **No secret or path leaks:** Never log API keys or leak local paths (`data/agent.db`, `.env`, home dirs) to LLM, outbound emails, or docs. Keep `.env`, `.agent/`, `data/` gitignored.
- **Isolated worktrees:** Write agents (`builder`, `writer`, `evolver`) MUST run in isolated worktrees (branch != `main`) and commit cleanly before merge.
- **Approval gates:** Ask user before installing packages, editing `.env`, touching `data/`/`.agent/`, or sending live emails.
- **Ultra-low verbosity:** Emit tables, bullets, paths, symbols, SHAs, and pass/fail counts only. Zero filler.
- **KB sync:** Read `knowledge_base/INDEX.md` before editing; update affected `knowledge_base/*.md` (and `README.md` if user-facing) in same commit.

## Verification Commands

```bash
uv run python -m compileall -q market_agent run_market_agent.py tests
uv run python -m unittest discover -s tests -v
```

## Documentation & Orchestration Routing

| Resource | Purpose |
| --- | --- |
| [Knowledge Base Index](knowledge_base/INDEX.md) | Modular KB map, reading order, word budgets |
| [KB Maintenance Prompts](knowledge_base/prompts.md) | Doc-update, audit, drift-check, evolution prompts |
| [Agent Orchestration Rules](.agents/rules/agent-orchestration.md) | SPOC, worktrees, model matrix, 2-stage evolution |
| [Coding Standards Rules](.agents/rules/coding-standards.md) | AST/CC/size caps, `.py` style, narrow exceptions |
| [Reusable Sub-Agents](.agents/agents/) | `researcher`, `builder`, `reviewer`, `writer`, `merger`, `evolver` |
| [Friction Logs](.agents/friction/README.md) | Hurdle schema & `evolver` distillation loop |

## Workspace Skills

| Skill | Trigger / Use When |
| --- | --- |
| [resend](.agents/skills/resend/SKILL.md) | Resend email API, React Email, webhooks, domains/DNS |
| [tavily-sdk](.agents/skills/tavily-sdk/SKILL.md) | `tavily-python` SDK search, extract, crawl, research |
| [tavily-search](.agents/skills/tavily-search/SKILL.md) | Live web search, URL extraction, site map/crawl (`tvly`) |
| [typesafe-ai](.agents/skills/typesafe-ai/SKILL.md) | TypeSafe Jev System One typed judgments, state design, guardrails |
