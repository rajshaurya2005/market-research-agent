---
tags: [kb, moc, index]
---

# Knowledge Base Index

Modular Obsidian/GitHub vault. Start at [AGENTS.md](../AGENTS.md); use [prompts.md](prompts.md) for doc updates.

## Reading Order

- **Any edit:** [AGENTS.md](../AGENTS.md) → [architecture.md](architecture.md) → domain note.
- **Tools/schemas/email:** [modules-and-tools.md](modules-and-tools.md) → [security-and-guardrails.md](security-and-guardrails.md).
- **DB/timers:** [data-and-scheduler.md](data-and-scheduler.md) → [architecture.md](architecture.md).
- **Env/gotchas/tests:** [operations-and-tests.md](operations-and-tests.md).
- **Agents/skills/sync:** [agents-and-skills.md](agents-and-skills.md) → [prompts.md](prompts.md).

## Vault Map & Budgets

| Note | Cap | Scope |
| --- | --- | --- |
| [INDEX.md](INDEX.md) | <=220 | MOC, reading order, invariants |
| [architecture.md](architecture.md) | <=380 | CLI, harness, budgets, lifecycle, dispatcher, webhook |
| [modules-and-tools.md](modules-and-tools.md) | <=420 | Modules, 13 `@tool`s, schemas, renderer |
| [data-and-scheduler.md](data-and-scheduler.md) | <=380 | SQLite WAL, profile store, scheduler |
| [security-and-guardrails.md](security-and-guardrails.md) | <=450 | SSRF, XSS, Jev gates, quotas, rate limits |
| [operations-and-tests.md](operations-and-tests.md) | <=400 | `.env`, gotchas, 10-file/143-test map, deferred |
| [agents-and-skills.md](agents-and-skills.md) | <=320 | Orchestration, 6 sub-agents, friction loop, model matrix, 4 skills |
| [prompts.md](prompts.md) | <=450 | KB update, audit, drift-check, evolution prompts |

## Hard Invariants

- `.py`: ZERO `#` comments, ZERO module docstrings (keep `@tool` docstrings).
- Zero hardcoding; SQLite `user_id` isolation; single-thread email; zero secret/path leaks; update affected notes in the same commit.

## Related

- [AGENTS.md](../AGENTS.md)
- [README.md](../README.md)
- [prompts.md](prompts.md)
