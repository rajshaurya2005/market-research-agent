# Resend API & Ecosystem Reference

Official docs: https://resend.com/docs

---

## 1. Emails API (`/emails`)

Operations: `emails.send`, `emails.get`, `emails.list`, `emails.update`
(reschedule), `emails.cancel` (cancel scheduled email), and attachment retrieval.

### Key `emails.send` Parameters
| Field (TS / REST & Python) | Notes |
| :--- | :--- |
| `from` | Required. Verified domain address (or `onboarding@resend.dev` for sandbox). |
| `to` | Required. String or array of up to **50** recipients. |
| `subject` | Required. |
| `cc` / `bcc` | Optional string or array. |
| `replyTo` / `reply_to` | Optional reply-to address(es). |
| `html` / `text` / `react` / `template` | At least one body source. Plain `text` is auto-generated from `html` if omitted (pass `""` to disable). `react` is Node/TS SDK only. |
| `attachments` | Array of `{ filename, content (Buffer \| base64) \| path (URL), contentType?, contentId? }`. Use `contentId` for inline `cid:` images. **Max total email size: 40 MB**. |
| `scheduledAt` / `scheduled_at` | ISO 8601 timestamp or natural language (`"in 1 min"`, `"in 2 hours"`), up to **72 hours** ahead. |
| `tags` | Up to **75** `{ name, value }` pairs (ASCII letters, digits, `_`, `-`). |
| `headers` | Custom email headers object (e.g., `X-Entity-Ref-ID`). |

---

## 2. Batch Emails (`/emails/batch` — `batch.send`)

- Sends up to **100 emails** per request (chunk larger lists into groups of 100).
- **Unsupported in batch**: `attachments` and `scheduledAt`. Use `emails.send`
  if you need either.
- Supports idempotency keys (`idempotencyKey` in TS, `idempotency_key` in Python).

---

## 3. Contacts, Segments, Topics, Broadcasts, Templates & Inbound

- **Global Contacts & Segments** *(replaces deprecated Audiences API)*:
  - Contacts live globally (no `audience_id` required), support custom
    properties, and can belong to multiple **Segments** without double-counting
    quota.
  - **Topics** manage user-facing subscription / unsubscribe preferences.
- **Broadcasts (`/broadcasts`)**: Create, update, send, list, and delete
  campaigns targeting a Segment.
- **Templates (`/templates`)**: CRUD API (`create`, `get`, `update`, `delete`,
  `list`) supporting reusable templates with triple-mustache variables
  (`{{{VARIABLE_NAME}}}`) and fallback values.
- **Inbound Mail**: Receiving emails fires an `email.received` webhook with
  metadata; fetch full body and attachments via the API.

---

## 4. Webhooks (`/webhooks`)

Resend webhooks are powered by **Svix** with *at-least-once* delivery.

### Event Types
- **Outbound**: `email.sent`, `email.delivered`, `email.delivery_delayed`,
  `email.bounced`, `email.complained`, `email.opened`, `email.clicked`,
  `email.failed`, `email.scheduled`, `email.suppressed`.
- **Inbound**: `email.received`.

### Signature Verification (Node/TS SDK)
Always verify against the **raw, unparsed request body** (`await req.text()`):

```typescript
import { Resend } from 'resend';

const resend = new Resend(process.env.RESEND_API_KEY);

export async function POST(req: Request) {
  const payload = await req.text();
  const svixId = req.headers.get('svix-id')!;

  const event = resend.webhooks.verify({
    payload,
    headers: {
      id: svixId,
      timestamp: req.headers.get('svix-timestamp')!,
      signature: req.headers.get('svix-signature')!,
    },
    webhookSecret: process.env.RESEND_WEBHOOK_SECRET!,
  });

  // Deduplicate using svixId (e.g., Redis/DB with 24h TTL) before processing
  return new Response('ok', { status: 200 });
}
```

---

## 5. React Email Integration

- Install: `npm install react-email` (older projects may use
  `@react-email/components`).
- Core primitives: `<Html>`, `<Head>`, `<Preview>`, `<Body>`, `<Container>`,
  `<Heading>`, `<Text>`, `<Button>`, `<Tailwind>`.
- Local preview server: add `"email:dev": "email dev"` to `package.json` and
  run `npm run email:dev` (`http://localhost:3000`).
- Send directly in Node/TS:
  ```typescript
  await resend.emails.send({
    from: 'Acme <hello@yourdomain.com>',
    to: ['delivered@resend.dev'],
    subject: 'Welcome!',
    react: <WelcomeEmail firstName="Alex" />,
  });
  ```

---

## 6. Idempotency & Rate Limits

### Idempotency Keys
- Max **256 characters**, stored for **24 hours**.
- Recommended format: `<event-type>/<entity-id>` (e.g., `welcome-email/user_42`).
- Same key + same payload returns cached response; same key + different payload
  returns `409 Conflict`.
- **Node/TS**: `resend.emails.send(payload, { idempotencyKey: 'welcome/user_42' })`
- **Python**: `resend.Emails.send(params, idempotency_key="welcome/user_42")`
- **REST**: `Idempotency-Key` header | **SMTP**: `Resend-Idempotency-Key` header.

### Rate Limits
- Default: **10 requests/second per team** (shared across all API keys; no
  burst).
- Response headers: `ratelimit-limit`, `ratelimit-remaining`, `ratelimit-reset`,
  `retry-after` (plus `x-resend-daily-quota` / `x-resend-monthly-quota` on free
  plans).
- Retry `429` and `5xx` with **exponential backoff + jitter** and an
  **idempotency key**.

---

## 7. Official SDKs, CLI & MCP Server

| Ecosystem | Command / Endpoint |
| :--- | :--- |
| Node.js / TS | `npm install resend` |
| Python | `pip install resend` |
| Go | `go get github.com/resend/resend-go/v2` |
| Rust | `resend-rs` (crates.io) |
| Ruby | `gem install resend` |
| PHP / Laravel | `composer require resend/resend-php` (`resend/resend-laravel`) |
| Java | `com.resend:resend-java` |
| .NET | `dotnet add package Resend` |
| CLI | `npx resend-cli --help` |
| Remote MCP | `https://mcp.resend.com/mcp` |
| Local MCP | `npx -y resend-mcp` |
