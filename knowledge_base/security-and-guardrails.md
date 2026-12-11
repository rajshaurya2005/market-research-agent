---
tags: [kb, security, guardrails, jev, ssrf]
---

# Security & Guardrails

## Network & SSRF Safety (`market_agent/net_safety.py`)

- `validate_public_https_url`: requires public FQDN/IP over `https` (`http` only if `allow_http=True`), rejects credentials, control chars, non-canonical numeric IPs, `.localhost`/`.local`/`.internal`, and private/loopback/link-local/CGNAT (`100.64.0.0/10`)/NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`)/6to4/Teredo/IPv4-mapped IPv6/site-local addresses (`resolve_dns=True`).
- `sanitize_result_url`: drops URLs `>500` chars or non-`http(s)` without mid-slicing; `safe_fetch_bytes`: hop-by-hop redirects (`max_redirects=3`) + `1_048_576` B cap (`ResponseTooLargeError`).
- `SPOT_METAL_CODES` / `SpotMetalCode`: allowlist `{XAU, XAG, XPT, XPD, HG}` via `validate_spot_metal_code`.

## Schema Quotas & Caps (`market_agent/schemas/`, `core/constants.py`)

- Strict Pydantic v2 `extra="forbid"` (`extra="ignore"` only on `ResendWebhook*`).
- **Quotas:** `MAX_TICKERS=25`, `MAX_CRYPTO=15`, `MAX_METALS=5`, `MAX_TOPICS=15`, `MAX_FEEDS=5`, `MAX_FEEDBACK_RULES=15`, `MAX_ITEMS_PER_SOURCE=5`, `MAX_SCHEDULES=8`, `MAX_DAILY_TIMES=4`, `_MAX_PRICE_THRESHOLDS=50`.
- **Bounds:** `MIN_INTERVAL_MINUTES=30`, `MAX_INTERVAL_MINUTES=525_600`, `MAX_INTERVAL_HOURS=8760`, `MAX_SEARCH_DOMAINS=10`, `MAX_URL_LENGTH=500`, `SEARCH_CONTENT_MAX_CHARS=800`, `INBOUND_BODY_MAX_CHARS=8000`.

## Jev Screening & Deterministic Grounding (`guards/`, `research/`, facade `jev_guard.py`)

- Model (`guards/client.py`): TypeSafe `jev-1.14.0` (`TYPESAFE_MODEL`); `guard_mode` ∈ `{auto, required, off}` (`required` when `MARKET_AGENT_SERVER_MODE=1`). `GuardDecision.metadata` carries structured triage/catalyst outputs.
- **5 Jev Gates (`screeners.py`, `content_screeners.py`, `questions.py`):**
  1. Inbound (`screen_inbound_email`): bundles `triage_{deep_research,settings_only,multi_question}` `Noul`s (attached as `guard_metadata` by `tools/inbound_mail.py`); `allow`, `review` (`>=0.3`, untrusted pin), `quarantine` (`>0.7` or severity `>=2.0`), or `defer` (transient retry).
  2. External/search (`screen_external_items`, `screen_search_results`): strips indirect injection (`>0.5`), search low relevance (`<0.5`), and optional external `rel_{idx}` relevance (`relevance_context`, `min_relevance`).
  3. Alert catalysts (`screen_alert_catalysts`): scores `<=20` items (`>0.7` default); numeric breaches still wake on Jev outage, catalyst-only defers on outage.
  4. State mutation (`screen_state_mutation`): screens prompt-shaping fields (`mutation_fields.py`, `>0.5` blocks).
  5. Outbound (`screen_outbound_email`): deterministic `find_ungrounded_links` + `contains_sensitive_leak` (`scanners.py`, `evidence.py`), then Jev check (fails closed).
- **Thread-Safe Evidence & Grounding:** `evidence_scope` binds per-scope `_EVIDENCE_LOCK` for concurrent prefetch/workers; `ground_digest_urls` (`research/map_reduce.py`) deterministically strips ungrounded `SpecialistDigest.cited_urls` against bundle + evidence URLs and marks `grounded=False`.
- **Routing Security Pins:** `untrusted_review` pins `fast`/`low`/Tier 1 (max 4096 tokens) and disables `web_search` (`ExecutionBudgetHook.for_tier(..., allow_web_search=False)`); `MARKET_AGENT_ALLOWED_MODELS` enforces an allowlist on primary and fallback models (`research/model_router.py`).
- **Leak Detection (`scanners.py`):** `_SECRET_ENV_VARS` covers all LLM provider keys (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `LITELLM_API_KEY`, `MISTRAL_API_KEY`, `OLLAMA_API_KEY`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`, `MARKET_AGENT_LLM_API_KEY`, `LLAMA_API_KEY`, `WRITER_API_KEY`), core secrets (`RESEND_API_KEY`, `TYPESAFE_API_KEY`, `TAVILY_API_KEY`, `RESEND_WEBHOOK_SECRET`, `COINGECKO_API_KEY`), and `AGENT_DB_PATH`, plus token/path regexes.

## Email Rendering, Rate Limits & Auth

- **`rendering/` (`email_renderer.py`):** `sanitize_subject` (max 160), `html.escape`, `validate_rendered_html` (bans unsafe tags/`on*`/`srcdoc`/`url(`/unsafe URIs/unverified links).
- **Rate Limits (`storage/events.py`, pruned `>48h`):** inbound LLM `5/hr` & `20/day`, outbound `20/day`, `web_search` `15/day`, cooldown `1/hr`.
- **Webhook & Inbound Auth:** 256 KB `413`, UTF-8/Svix `400`, HMAC-SHA256, `svix_id` dedup, auto-reply filter; `resolve_user_for_inbound` requires exact `to == user.reply_to` AND `from == user.email`, rejects SPF/DKIM/DMARC `fail`/`softfail`, preserves single-thread `References` (`<=20`).

## Related

- [Knowledge Base Index](INDEX.md)
- [Architecture & Execution Lifecycle](architecture.md)
- [Data & Scheduler](data-and-scheduler.md)
- [Operations, Gotchas & Tests](operations-and-tests.md)
