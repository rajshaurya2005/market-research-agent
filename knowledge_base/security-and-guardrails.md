---
tags: [kb, security, guardrails, jev, ssrf]
---

# Security & Guardrails

## Network & SSRF Safety (`market_agent/net_safety.py`)

- `validate_public_https_url`: requires public FQDN/IP over `https` (or `http` only if `allow_http=True`), rejects credentials, control chars, whitespace, non-canonical numeric IPs, `.localhost`/`.local`/`.internal`, and private/loopback/link-local/CGNAT (`100.64.0.0/10`)/NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`)/6to4/Teredo/IPv4-mapped IPv6/site-local addresses (checks DNS resolution when `resolve_dns=True`).
- `sanitize_result_url`: drops URLs `>500` chars or non-`http(s)`—never mid-slices.
- `safe_fetch_bytes`: manual hop-by-hop redirect validation (`max_redirects=3`) + streaming `1_048_576` B (1 MB) cap (`ResponseTooLargeError`).
- `SPOT_METAL_CODES` / `SpotMetalCode`: strict allowlist `{XAU, XAG, XPT, XPD, HG}` via `validate_spot_metal_code`.

## Schema Quotas & Caps (`market_agent/schemas/`, `core/constants.py`)

- Strict Pydantic v2 `ConfigDict(extra="forbid")` on `inputs.py`/`profile.py`/`schedule.py`; `extra="ignore"` only on `ResendWebhook*`.
- **Quotas:** `MAX_TICKERS=25`, `MAX_CRYPTO=15`, `MAX_METALS=5`, `MAX_TOPICS=15`, `MAX_FEEDS=5`, `MAX_FEEDBACK_RULES=15`, `MAX_ITEMS_PER_SOURCE=5`, `MAX_SCHEDULES=8`, `MAX_DAILY_TIMES=4`.
- **Bounds:** `MIN_INTERVAL_MINUTES=30`, `MAX_INTERVAL_MINUTES=525_600`, `MAX_INTERVAL_HOURS=8760`, `MAX_SEARCH_DOMAINS=10`, `MAX_URL_LENGTH=500`, `SEARCH_CONTENT_MAX_CHARS=800`, `INBOUND_BODY_MAX_CHARS=8000`.

## Jev Screening & Deterministic Checks (`market_agent/guards/`, facade `jev_guard.py`)

- Model (`guards/client.py`): TypeSafe `jev-1.14.0` (`TYPESAFE_MODEL`). `guard_mode` ∈ `{auto, required, off}`; defaults to `required` when `MARKET_AGENT_SERVER_MODE=1`.
- **4 Gates (`guards/screeners.py`, `content_screeners.py`, `questions.py`):**
  1. Inbound email (`screen_inbound_email`): `allow`, `review` (`>=0.3`, activates `use_untrusted_review`, disables `web_search`), `quarantine` (`>0.7` or severity `>=2.0`, marks `quarantined`), or transient `defer` (`guard_unavailable`/`guard_api_error`, leaves unprocessed for retry).
  2. External data (`screen_external_items`, `screen_search_results`): filters indirect injection (`>0.5`) and low relevance (`<0.5`).
  3. State mutation (`screen_state_mutation`): inspects prompt-shaping fields (`guards/mutation_fields.py`) before profile/schedule writes (`>0.5` blocks).
  4. Outbound email (`screen_outbound_email`): deterministic `find_ungrounded_links` + `contains_sensitive_leak` (`guards/scanners.py`, `guards/evidence.py`), then Jev grounding/safety check (fails closed on API error).
- **Leak Detection (`guards/scanners.py`):** `_SECRET_ENV_VARS` (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `RESEND_API_KEY`, `TYPESAFE_API_KEY`, `TAVILY_API_KEY`, `RESEND_WEBHOOK_SECRET`, `COINGECKO_API_KEY`, `AGENT_DB_PATH`) + token/local-path regexes (`scrub_sensitive_text`, `sanitize_search_query`).

## Email Rendering, Rate Limits & Auth

- **`rendering/` (facade `email_renderer.py`):** `sanitize_subject` (`core/mail_headers.py`, strips CRLF/control chars, max 160); `html.escape`; `validate_rendered_html` (`rendering/sanitizer.py`: bans `script`/`iframe`/`svg`/`style`/`form`/etc., `on*` & `srcdoc` attrs, `url(`/unsafe CSS tokens, `javascript:`/`data:`/`vbscript:`/`file:` URIs, unverified links).
- **SQLite Rate Limits (`storage/events.py` via `db.py`, pruned `>48h`):** inbound LLM `5/hr` & `20/day`, outbound email `20/day`, `web_search` `15/day`, cooldown reply `1/hr`.
- **Webhook (`webhook_server.py`):** streaming `262_144` B (256 KB) cap → `413`; UTF-8 & required `svix-{id,timestamp,signature}` → `400`; HMAC-SHA256 `resend.Webhooks.verify`; `svix_id` dedup; `is_auto_reply_headers` (`core/mail_headers.py`).
- **Inbound Auth & Threading (`storage/users.py`, `tools/{inbound_filters,threading_utils}.py`):** `resolve_user_for_inbound` requires strict `parseaddr` match on BOTH `to == user.reply_to` AND `from == user.email`, rejects SPF/DKIM/DMARC `fail`/`softfail`, maintains RFC 5322 single-thread `In-Reply-To` & `References` (max 20 IDs, root first).

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
