---
tags: [kb, sqlite, data, scheduler]
---

# Data & Scheduler

## SQLite WAL Store (`market_agent/storage/`, facade `db.py`)

- Default path: `data/agent.db` (`AGENT_DB_PATH`).
- `storage/connection.py`: `connect_db` (`busy_timeout=15000`, `foreign_keys=ON`, `open_db`), `use_user_context`, `get_user_lock` (`RLock`), `immediate_transaction`.
- `storage/migrations.py`: `init_db` sets `WAL` + `synchronous=NORMAL` once per inode (`_INIT_LOCK`), runs migrations, imports legacy YAML.
- Domain modules: `users.py` (`create_user`, `list_users`, `resolve_user_for_inbound`), `events.py` (`processed_emails`, `rate_limit_events`, `webhook_events`), `schedules.py` & `schedule_codec.py` (`query_due_schedule_users`, failure backoff).

| Table | Primary Key | Key Columns & Indexes |
| --- | --- | --- |
| `users` | `user_id` | `email`, `reply_to`, `profile_json`, `created_at`, `updated_at`; partial UNIQUE `users(reply_to) WHERE reply_to != ''` and `users(email, reply_to) WHERE email != ''`. |
| `schedules` | `(user_id, schedule_id)` | `label`, `enabled`, `kind`, `timezone`, `config_json`, `last_run_at`, `next_run_at`, `failure_count`, `backoff_until`; `idx_schedules_due(enabled, next_run_at)`. |
| `processed_emails` | `(user_id, email_id)` | `processed_at`, `status` (`processed` \| `quarantined`); `idx_processed_emails_id(email_id)`. |
| `rate_limit_events` | `id` | `user_id`, `bucket`, `created_at`; `idx_rate_limit_lookup(user_id, bucket, created_at)` (pruned `>48h`). |
| `webhook_events` | `svix_id` | `event_type`, `received_at`; `idx_webhook_events_received_at(received_at)` (pruned `>7d`). |

## Profile Persistence (`storage/{profiles,profile_rules}.py`, facade `config_store.py`)

- `mutate_profile` runs atomic read-modify-write inside `BEGIN IMMEDIATE` under `get_user_lock(uid)`.
- Protected fields rejected in `profile_rules.py`: `user.email`, `inbox`, `schedules`, `processed_email_ids`.
- `processed_emails` is decoupled from profile reads/writes (`load_profile` returns `processed_email_ids: []`).
- Enforces quotas (`core/constants.py`) and HTTPS-only `news_feeds` URLs before commit; legacy `config/profile.yaml` imports into empty default DB as user `default`.

## Deterministic Scheduler & Tier 0b Alerts (`scheduler.py`, `research/alerts.py`)

- Stdlib `zoneinfo.ZoneInfo`; kinds: `interval` (`>= MIN_INTERVAL_MINUTES`, default 30), `daily` (`<= MAX_DAILY_TIMES=4` sorted `HH:MM`), `once` (ISO `run_at`, disabled post-run).
- **Day & Window Filters:** `days` (`all`, `market_days`, `mon`..`sun`); paired `window_start`/`window_end` via `_snap_to_allowed_window`.
- **Lead-Time, Anti-Double-Fire & Backoff:** `get_due_schedules` selects non-backed-off due schedules within `SCHEDULE_LEAD_TIME_SECONDS` (60s); `mark_schedules_run` anchors `max(ran_at, existing_next)`; `record_schedule_failure` uses `SCHEDULE_BACKOFF_MINUTES = (5, 15, 60, 240, 360)`.
- **Alert-Only Watch Mode (`alert_only` / `alert_thresholds`):** Persisted in `schedules.config_json` via `storage/schedule_codec.py` (0 SQLite migrations). Wired live via `dispatcher/tick_research.py` (`execute_routed_tick`) and `research/{router,prefetch,alerts}.py`: routes `tier_0b`, runs `prefetch_research_bundle` + `evaluate_alert_triggers` (merges `pct_change_1d`, `price_above`, `price_below`, `catalyst_threshold` across due schedules), and escalates to Tier 1 only when triggered.

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Modules & Tools](modules-and-tools.md)
- [Security & Guardrails](security-and-guardrails.md)
