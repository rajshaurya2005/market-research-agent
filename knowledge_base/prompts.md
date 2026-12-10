---
tags: [kb, prompts, maintenance, audit]
---

# KB Maintenance Prompts

Copy-paste prompts for KB sync, audits, and closed-loop evolution.

## P1: Post-Code KB Sync

```text
Inspect `git diff main...HEAD` (or recent commits) and read `knowledge_base/INDEX.md` plus affected `knowledge_base/*.md`.
Update changed symbols, quotas, tables, env vars, CLI flags, or test counts in `knowledge_base/*.md` (and `README.md` if user-facing).
Preserve YAML frontmatter, `## Related` links, relative Markdown links (no wikilinks), and ultra-low verbosity. Report `{files_updated, word_counts, diff_summary}`.
```

## P2: Security & Constant Drift Audit

```text
Audit `knowledge_base/{security-and-guardrails,data-and-scheduler}.md` against `market_agent/{core,schemas,storage,rendering,guards,tools}/` and `market_agent/{net_safety,scheduler,webhook_server}.py`.
Verify numeric caps, rate limits, backoffs, `_SECRET_ENV_VARS`, Jev thresholds/modes, SSRF rules, and SQLite indexes match code.
Emit `MATCH` or `{doc_file, code_file, symbol, doc_value, code_value, fix}`; fix drift if writable.
```

## P3: New Module / Tool Onboarding

```text
A module or `@tool` was added to `market_agent/`.
Read `market_agent/__init__.py`, `market_agent/tools/`, and `market_agent/dispatcher/`, then update:
1. `knowledge_base/modules-and-tools.md` (module map, exact `ALL_AGENT_TOOLS` count/list, `__all__` count, ContextVars, locks, external APIs).
2. `knowledge_base/architecture.md` (harness budgets, lifecycle, registry assertions).
3. `knowledge_base/operations-and-tests.md` (env vars, gotchas, test files/counts).
Verify zero secrets or local paths leaked.
```

## P4: Agent / Skill Wiring Sync

```text
Diff `.agents/{agents,rules}/*.md` and `.agents/skills/*/SKILL.md` against `knowledge_base/agents-and-skills.md`, `AGENTS.md`, and `knowledge_base/INDEX.md`.
Confirm roles, tool allowlists, explicit model IDs (`gemini-4-neon-*`, ALWAYS `gemini-4-hydrogen-*` for `merger`), tier fallbacks, and skill links resolve; flag broken upstream `SKILL.md` links without editing vendored skills.
```

## P5: Obsidian Graph & Budget Lint

```text
Read-only lint across `knowledge_base/*.md`, `AGENTS.md`, `README.md`:
1. Confirm `knowledge_base/*.md` has YAML frontmatter (`tags: [...]`), H1, `## Related`.
2. Zero wikilinks, stale links, local paths, or secrets.
3. Every relative link resolves to an existing file.
4. Report `wc -w` and flag budget overruns.
```

## P6: 2-Stage Closed-Loop Evolution (`evolver`)

```text
Stage 1 (Policy, `.md` only): Run `evolver` (`pro`) in an isolated worktree (`branch != main`). Inspect `.agents/friction/*.md` (excluding `README.md`) and/or explicit new determinations against `AGENTS.md`, `knowledge_base/INDEX.md`, `.agents/rules/{agent-orchestration,coding-standards}.md`, and `tests/test_code_quality.py`.
Distill lessons into `.md` upgrades without weakening invariants, model policy, or word caps; `git rm` processed logs; verify YAML/links/budgets and `compileall` + `unittest`; emit `code_alignment: [] | [{rule, gate_test, target_paths, blast_radius}]` for `reviewer` (`pro`) + `merger` (`flash`).
Stage 2 (`.py` only if `code_alignment` non-empty): surgical (`<=3` files) auto-runs test-first `builder` (`tests/test_code_quality.py` first) -> `reviewer` (`pro`) -> `merger` (`flash`); large (`>3` files/structural) pauses for approval.
```

## Related

- [Knowledge Base Index](INDEX.md)
- [Agents & Skills](agents-and-skills.md)
- [Security & Guardrails](security-and-guardrails.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
