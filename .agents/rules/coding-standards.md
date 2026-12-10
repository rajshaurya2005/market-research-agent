---
trigger: always_on
---

# Coding Standards & Quality Gates

Canonical code invariants enforced by `tests/test_code_quality.py`. Align designs with `AGENTS.md` and `knowledge_base/INDEX.md`.

## 1. Size & Complexity Caps (`market_agent/`, `run_market_agent.py`)
- **Production file length:** `<=350` lines (target `<=300`L).
- **Function executable body:** `<=45` lines (excluding optional `@tool` docstring).
- **Max AST nesting depth:** `<=3` (`elif` stays at parent `if` depth).
- **Strict AST cyclomatic complexity:** `<=10` (base `1` + branches + `BoolOp` + `comprehension` with `ifs` + `Match`).

## 2. Python Style & Error Handling
- **Zero `#` comments** across all `.py` files (`market_agent/`, `run_market_agent.py`, `tests/`).
- **Zero leading module-level triple-quoted docstrings** across all `.py` files; preserve ONLY concise `@tool` function docstrings in `market_agent/tools/*.py`.
- **Narrow exceptions only:** ZERO bare `except:` or broad `except Exception:` (including tuples) in production `.py` files.

## 3. Architecture & Contract Stability
- **Acyclic DAGs:** `0` circular imports across `market_agent/` subpackages.
- **Patch seams:** Backward-compatible facades (`db.py`, `config_store.py`, `email_renderer.py`, `jev_guard.py`, subpackage `__init__.py`) MUST resolve collaborators via `core.resolve_facade_attr` (`resolve_tool_attr`, `resolve_dispatcher_attr`) for `unittest.mock.patch` seams.
- **Public contracts:** Maintain exact `ALL_AGENT_TOOLS` (`13`) and `market_agent.__all__` (`57`) exports.

## 4. Canonical Verification Gate
```bash
uv run python -m compileall -q market_agent run_market_agent.py tests
uv run python -m unittest discover -s tests -v
```
- `tests/test_code_quality.py` is the sole AST/CC gate; NEVER run ad-hoc CC scripts.
