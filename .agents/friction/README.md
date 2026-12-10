# Friction Logs

- **Filename:** `<YYYY-MM-DD>-<agent>-<slug>.md` (parallel-worktree conflict-free).
- **Signal filter:** Log ONLY non-trivial hurdles solved via reasoning or trial-and-error (missing context, broken assumptions, tool/API quirks, repeat review misses). Never log routine work or typos.
- **Lifecycle:** `evolver` distills logs into durable doc/rule/agent updates and `git rm`s processed entries.

## Schema (<=80 words)

```markdown
---
date: YYYY-MM-DD
agent: builder|writer|merger|evolver|researcher|reviewer
area: <module|doc|tool|workflow>
severity: low|med|high
---
- **Hurdle:** ...
- **Root cause:** ...
- **Resolution:** ...
- **Suggested fix:** ...
```
