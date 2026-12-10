---
name: resend
description: >-
  Guides coding agents through onboarding, integrating, testing, and operating
  the Resend email API and React Email ecosystem (TypeScript/Node, Python, Go,
  Rust, and REST). Use this skill when the user wants to get started with
  Resend, send transactional or batch emails, build React Email templates,
  verify Resend webhooks, configure domains/DNS, or connect the Resend MCP
  server.
---

# Resend Email API Onboarding & Integration Skill

Use this skill to help a developer get started with **Resend** or integrate
Resend reliably into an application. Always check with the user before
installing packages, modifying `.env` files, or sending live emails.

---

## Guided Onboarding Workflow

Work through these steps in order when onboarding a user from scratch:

### 1. Pick Language & Setup
Ask which SDK/runtime the user wants (Node/TypeScript, Python, Go, Rust, Ruby,
PHP, Java, .NET, or raw REST):

- **Node.js / TypeScript**: `npm install resend`
- **Python**: `pip install resend` (or `uv add resend`)
- **Go**: `go get github.com/resend/resend-go/v2`
- **Rust**: `cargo add resend-rs`

Verify `RESEND_API_KEY` is configured in the environment or `.env` (never
hardcode keys or commit `.env`). Note that API keys can be scoped to **Full
access** or **Sending access** (domain-restricted); sending-only keys return
`403` on management endpoints (`/domains`, `/webhooks`, `/contacts`).

### 2. Send a Safe First Test Email
Before verifying a custom domain, use Resend's sandbox addresses:
- **From**: `Acme <onboarding@resend.dev>` (can only deliver to the account
  owner's email or `@resend.dev` test addresses)
- **To**: `delivered@resend.dev` (never test with fake addresses like
  `test@example.com` — they bounce and damage sender reputation)

Other simulated test recipients (supports `+label` tagging like
`bounced+checkout@resend.dev`):
- `delivered@resend.dev` — successful delivery
- `bounced@resend.dev` — hard bounce (`550 5.1.1`)
- `complained@resend.dev` — spam complaint
- `suppressed@resend.dev` — suppressed recipient

#### TypeScript / Node.js (`{ data, error }` — does NOT throw)
```typescript
import { Resend } from 'resend';

const resend = new Resend(process.env.RESEND_API_KEY);

const { data, error } = await resend.emails.send({
  from: 'Acme <onboarding@resend.dev>',
  to: ['delivered@resend.dev'],
  subject: 'Hello from Resend',
  html: '<p>It works!</p>',
});

if (error) {
  console.error('Resend error:', error);
  process.exit(1);
}
console.log('Sent email ID:', data.id);
```

#### Python (raises `ResendError`)
```python
import os
import resend
from resend.exceptions import ResendError

resend.api_key = os.environ["RESEND_API_KEY"]

try:
    email = resend.Emails.send({
        "from": "Acme <onboarding@resend.dev>",
        "to": ["delivered@resend.dev"],
        "subject": "Hello from Resend",
        "html": "<p>It works!</p>",
    })
    print("Sent email ID:", email["id"])
except ResendError as err:
    print("Resend error:", err)
```

**Verify**: Confirm the call returns an email `id` and check delivery status via
`emails.get(id)` or the Resend Dashboard.

### 3. Prepare for Production
1. **Verify a sending domain**: Add the domain in Resend (or via `/domains`) and
   publish its **SPF**, **DKIM**, and **DMARC** DNS records before sending to
   real users.
2. **Add idempotency keys** on all critical sends (e.g.,
   `order-confirmation/<order_id>`) so retries never duplicate emails.
3. **Handle rate limits**: Default team limit is **10 req/sec** (shared across
   all keys). Use `batch.send` (up to 100 emails/call) for bulk transactional
   sends, and retry `429`/`5xx` with exponential backoff + jitter + idempotency
   key.
4. **Optional — React Email**: In Node/TS projects, install `react-email`, run
   `email dev` for hot-reloading previews, and pass JSX directly via
   `react: <WelcomeEmail ... />`.
5. **Optional — Webhooks**: Verify Svix signatures (`svix-id`,
   `svix-timestamp`, `svix-signature`) against the **raw unparsed request body**
   using `resend.webhooks.verify(...)`, and deduplicate on `svix-id`.

### 4. Offer the Resend MCP Server (Ask First)
Ask the user if they want the official Resend MCP server configured in their
coding tool so agents can send test emails, inspect domains/DNS, and manage
contacts/webhooks directly:
- **Remote MCP (recommended)**: `https://mcp.resend.com/mcp`
  - Claude Code: `claude mcp add --transport http resend https://mcp.resend.com/mcp`
  - JSON (`mcp.json`): `{ "mcpServers": { "resend": { "url": "https://mcp.resend.com/mcp" } } }`
- **Local stdio MCP**: `npx -y resend-mcp`
- **CLI**: `npx resend-cli --help`

---

## Guardrails & Common Pitfalls

- **Check `{ error }` in Node/TS**: `resend.emails.send()` returns `{ data, error }`
  and does not throw on API errors.
- **No `attachments` or `scheduledAt` in `batch.send`**: Batch sends support up
  to 100 emails per call, but omit attachments and scheduling; use `emails.send`
  when either is needed.
- **Use Global Contacts + Segments, not Audiences**: The legacy Audiences API is
  deprecated; model audiences with Global Contacts, Segments, and Topics
  (unsubscribe preferences).
- **Never parse webhook JSON before signature verification**: Pass the raw body
  string (`await req.text()`) to `resend.webhooks.verify(...)`.
- **Never send from `onboarding@resend.dev` in production**: It is restricted to
  sandbox testing.
- **Always set a `User-Agent` header** when calling the REST API directly (raw
  HTTP clients without one can hit Cloudflare `403` error 1010).

---

## Detailed Reference

For full API parameters, webhook verification snippets, React Email setup,
idempotency rules, rate-limit headers, and Templates/Inbound Mail details, read
[api-reference.md](./references/api-reference.md).
