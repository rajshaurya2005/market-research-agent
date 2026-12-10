---
tags: [kb, agents, skills, orchestration]
---

# Agents & Skills

## Orchestration & Coding Policy

- Always-on rules: [agent-orchestration.md](../.agents/rules/agent-orchestration.md) & [coding-standards.md](../.agents/rules/coding-standards.md) (`tests/test_code_quality.py`).
- SPOC orchestrator; ultra-low verbosity; write agents (`builder`, `writer`, `evolver`) commit in isolated worktrees before `merger` integrates; solo/team/workflow/loop/graph (`send_message`).
- **2-Stage Closed-Loop Evolution:** Briefs permit `.agents/friction/<YYYY-MM-DD>-<agent>-<slug>.md` ([friction/README.md](../.agents/friction/README.md)); read-only agents emit `FRICTION:`. Stage 1 (`evolver`, `.md` only) distills logs or determinations, `git rm`s logs, emits `code_alignment`. Stage 2 runs ONLY if non-empty: `<=3` files auto-runs test-first `builder` → `reviewer` → `merger`; `>3`/structural pauses for approval.

## Reusable Agents & Model Matrix

Agents under `.agents/agents/` set `mainAgent: true`, `subagent: true`, `commandExecutionPolicy: sandbox`.

| Agent | Role & Scope | Explicit Model ID | Tier |
| --- | --- | --- | --- |
| [researcher](../.agents/agents/researcher.md) | Read-only local/web research & planning | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| [reviewer](../.agents/agents/reviewer.md) | Read-only auditor & `compileall`/`unittest` | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| [evolver](../.agents/agents/evolver.md) | `.md`-only Stage 1 evolver (worktree) | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| [builder](../.agents/agents/builder.md) | Test-first code implementer (worktree) | `gemini-4-neon-medium` / `gemini-4-neon-high` | `inherit` / `pro` |
| [writer](../.agents/agents/writer.md) | `.md`-only doc maintainer (worktree) | `gemini-4-neon-medium` / `gemini-4-neon-high` | `inherit` / `pro` |
| [merger](../.agents/agents/merger.md) | Multi-branch integrator & conflicts | ALWAYS `gemini-4-hydrogen-medium` / `gemini-4-hydrogen-high` | `flash` |

Use explicit IDs (`swarm`, `agy --model`, `conversations`, SDK); tier fallbacks on `invoke_subagent`/`run_workflow`.

## Workspace Skills

| Skill | When to Read |
| --- | --- |
| [resend](../.agents/skills/resend/SKILL.md) | Resend email, React Email, webhooks, domains/DNS, MCP. |
| [tavily-sdk](../.agents/skills/tavily-sdk/SKILL.md) | `tavily-python` search, extract, crawl, research. |
| [tavily-search](../.agents/skills/tavily-search/SKILL.md) | Live web search, URL extraction, `tvly` CLI. |
| [typesafe-ai](../.agents/skills/typesafe-ai/SKILL.md) | TypeSafe Jev (`Noul`/`Choice`/`Score`/`Box`) questions/state. |

> **Skill Note:** Upstream `references/` in `tavily-{sdk,search}` are absent locally; only `resend/references/api-reference.md` is vendored.

## Related

- [Knowledge Base Index](INDEX.md)
- [AGENTS.md](../AGENTS.md)
- [README.md](../README.md)
- [KB Maintenance Prompts](prompts.md)
