---
trigger: always_on
---

# Agent Orchestration & Sub-Agent Rules

## 1. Main Agent Role (SPOC & Orchestrator)
- Act as Single Point of Contact (SPOC) and sub-agent orchestrator.
- Guard the main context window: delegate research, coding, reviews, merges, and doc updates to `.agents/agents/*`.
- Handle directly only trivial single-step lookups or user clarification.

## 2. Ultra-Low Verbosity (Mandatory)
- Applies to orchestrator and every sub-agent.
- Emit bullets, file paths, symbol names, SHAs, and pass/fail counts only. Zero filler, greetings, or prose padding.

## 3. Worktree Isolation
- Write agents (`builder`, `writer`, `evolver`) MUST run in isolated git worktrees (`workspace="branch"` or `.worktrees/<name>`).
- Write agents commit all changes to their branch before finishing.
- NEVER kill or remove a write-agent worktree/branch until `merger` integrates it into the target branch.

## 4. Orchestration Modes & Comms
- Modes: solo, team (`builder`+`reviewer`, parallel duos), workflows, loops, and graphs.
- Peer and cross-team coordination uses `send_message` directly (design handoffs, review cycles, contract checks).
- Ping parent/orchestrator only on completion, blocker, or final verdict.

## 5. Model Assignment Matrix
| Agent | Workload | Explicit Model ID | Tier Fallback |
| --- | --- | --- | --- |
| `researcher` | Highest intellectual load (deep/security vs focused) | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| `reviewer` | Highest intellectual load (deep/security vs focused) | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| `evolver` | Highest intellectual load (multi-log vs focused) | `gemini-4-neon-high` / `gemini-4-neon-medium` | `pro` |
| `builder` | Orchestrator picks by complexity (standard vs complex/multi-file) | `gemini-4-neon-medium` / `gemini-4-neon-high` | `inherit` / `pro` |
| `writer` | Orchestrator picks by complexity (standard vs complex/multi-file) | `gemini-4-neon-medium` / `gemini-4-neon-high` | `inherit` / `pro` |
| `merger` | ALWAYS Hydrogen (clean/minor vs multi-branch/complex conflicts) | `gemini-4-hydrogen-medium` / `gemini-4-hydrogen-high` | `flash` |

- Use explicit model IDs where supported (`swarm`, `agy --model`, `conversations`, SDK); use tier fallbacks (`pro`, `inherit`, `flash`) on `invoke_subagent`/`run_workflow`.

## 6. Knowledge Base & Repo Invariants
- Reference `AGENTS.md`, `.agents/rules/coding-standards.md`, and `knowledge_base/INDEX.md`: read before editing any module; update affected `knowledge_base/*.md` (and `README.md` if user-facing) in the same commit.
- `.py` files follow `.agents/rules/coding-standards.md`: ZERO `#` comments, ZERO leading module-level triple-quoted docstrings (preserve concise `@tool` docstrings in `market_agent/tools/*.py`), narrow exceptions, and AST/size/export caps enforced by `tests/test_code_quality.py`.
- Verify code changes via `uv run python -m compileall -q market_agent run_market_agent.py tests` + `uv run python -m unittest discover -s tests -v`.
- Never install packages, edit `.env`, touch `data/` or `.agent/`, or send live emails without explicit user approval.

## 7. Friction Logging & 2-Stage Closed-Loop Evolution
- **Mandatory brief allowance:** Every write-agent and `reviewer` task brief MUST permit `.agents/friction/<YYYY-MM-DD>-<agent>-<slug>.md` alongside owned code/doc paths.
- Write agents (`builder`, `writer`, `merger`, `evolver`) drop a `.agents/friction/<YYYY-MM-DD>-<agent>-<slug>.md` entry (schema in `.agents/friction/README.md`) ONLY for meaningful hurdles solved via trial-and-error (missing context, broken assumptions, tool/API quirks, repeat review misses).
- Read-only agents (`researcher`, `reviewer`) emit an optional terse `FRICTION:` block in their report for their paired write agent or orchestrator to log.
- **Stage 1 (Policy, `.md` only):** Invoke `evolver` (`pro`) in an isolated worktree to distill `.agents/friction/*.md` and/or new coding determinations into canonical docs/rules/agents, `git rm` processed logs, and emit `code_alignment: [] | [{rule, gate_test, target_paths, blast_radius}]`; reviewed by `reviewer` (`pro`), merged by `merger` (`flash`).
- **Stage 2 (Conditional Code Alignment, `.py`):** Triggered ONLY when `code_alignment` is non-empty. Surgical alignment (`<=3` files, 0 dep/env/data/live-email changes) runs automatically via `builder` (test-first: update `tests/test_code_quality.py` first, then refactor violating files) → `reviewer` (`pro`) → `merger` (`flash`). Large alignment (`>3` files or structural) pauses for user approval first.
