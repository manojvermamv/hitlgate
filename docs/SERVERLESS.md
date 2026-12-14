# Serverless and webhook deployment

Polling is the default because it needs no public URL. A webhook exists for
environments that cannot hold a long-lived `getUpdates` loop: containers behind a
load balancer, AWS Lambda, Vercel, or any platform that already gives you HTTPS.

The decision logic does not change. Both modes call the same pure function:

```python
from hitlgate import handle_update

result = handle_update(update, store=store, settings=settings)
# result.press.changed, .toast, .replace_text, .chat_id, .message_id
```

`hitlgate/channels/telegram/polling.py` and `webhook.py` are thin runners around
it. If a scenario passes in one mode it passes in the other; the test suite runs
the same recorded updates through both.

---

## 1. Switch the bot

Run `hitl setup --mode webhook` to save settings locally. The first check can report a missing webhook until you register it. Supply the same settings to the receiver through its environment.

Telegram allows **one** update consumer per bot token. Setting a webhook makes
`getUpdates` return `409 Conflict`, so the switch is explicit:

```bash
# polling: remove any webhook, then poll
hitl telegram mode polling
hitl serve                       # long-poll listener in this process

# webhook: register the URL; Telegram starts POSTing immediately
hitl telegram mode webhook --url https://bot.example.com/telegram/webhook
uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080
```

Useful flags:

| Flag | Effect |
|---|---|
| `--url` | Webhook URL; must be `https://`. Falls back to `HITL_PUBLIC_URL`. |
| `--secret` | `secret_token` sent to Telegram. Default: `HITL_WEBHOOK_SECRET`, which is derived from `HITL_SECRET` when unset. The server must use the same value. |
| `--drop-pending` | Discard updates queued while the bot was offline (`deleteWebhook` / `setWebhook`). |

`hitl telegram info` prints the bot identity from `getMe` and is a cheap way to
check that the token and network path work.

Set the secret explicitly in production so it survives token rotation:

```bash
# .env on the server and wherever you run `hitl telegram mode`
HITL_SECRET=...                       # HMAC key for buttons
HITL_WEBHOOK_SECRET=...               # 1-256 chars, A-Z a-z 0-9 _ -
HITL_PUBLIC_URL=https://bot.example.com/telegram/webhook
```

If `HITL_WEBHOOK_SECRET` is empty the service **rejects every request** rather
than accepting unsigned ones.

## 2. Endpoint contract

| Request | Response |
|---|---|
| `GET /health` | `200 {"ok": true}` |
| `POST /telegram/webhook`, no secret header | `401` |
| `POST /telegram/webhook`, wrong secret | `403` |
| `POST /telegram/webhook`, malformed JSON | `400` |
| `POST /telegram/webhook`, valid secret, handled or ignored | `200` |
| Update could not be committed | `503` |
| anything else | `404` / `405` |

Rules enforced before or during processing:

1. `X-Telegram-Bot-Api-Secret-Token` is compared in constant time **before** the
   body is parsed (`hmac.compare_digest`).
2. SQLite commits the update ID, decision and event together. A failed transaction returns `503` so Telegram can retry.
3. The runner attempts to acknowledge valid taps after the commit. A failed chat edit cannot roll back a recorded decision. Replays return `200` without deciding twice.


## 3. Who waits?

A webhook invocation decides; it does not wait. That is fine because the
**caller** waits, and the caller is usually a long-lived process:

```
agent / CI job ── submit ──▶ Telegram ── press ──▶ webhook ──▶ store
      ▲                                                        │
      └──────────────── wait_for(request_id) ◀────────────────┘
```

Two shapes are supported:

```python
# A. Blocking, in a process that can wait
d = hitl.ask("Deploy?", timeout=900)

# B. Split, for serverless or an HTTP handler
request = hitl.submit("Deploy?", timeout=900)
# return request.id to the caller, or store it
...
d = hitl.wait_for(request.id, timeout=900)
```

An inbound webhook retry replays an update ID. An outbound send with a lost response is different. On `DeliveryUncertain`, persist the request ID from the exception and check the stored state before invoking the job again. Use the same stable idempotency key for automatic retries of the same operation. See [delivery recovery](OPERATIONS.md#recover-from-uncertain-delivery).

From the CLI:

```bash
hitl ask "Deploy?" --submit          # prints the request id, exits 0
hitl wait a31de161fbb4 --timeout 10m # blocks; same exit codes as ask
hitl get a31de161fbb4 --json         # non-blocking peek
```

`wait_for` re-reads the store every 0.5 s, so the waiter and the webhook may be
different processes and even different machines — as long as they share a store.

**The shared-store rule.** A webhook and a waiter in separate processes must use
a store both can reach:

| Store | Shared across processes? | Use for |
|---|---|---|
| `Store` (SQLite file) | Yes, on one host with local storage | CLI, daemon, single container |
| `MemoryStore` | **No** | Tests, demos, one-shot handlers |
| Postgres / Redis / DynamoDB / D1 | Yes | Planned; implement `StoreProtocol` |

`open_store("data/hitl.sqlite")` is the default; `open_store(":memory:")` is the
ephemeral one. SQLite over a network filesystem is not supported.

## 4. AWS Lambda

The handler is API Gateway HTTP API v2 / Function URL compatible.

```yaml
# SAM
Resources:
  HitlWebhook:
    Type: AWS::Serverless::Function
    Properties:
      Handler: hitlgate.serverless.aws_lambda.handler
      Runtime: python3.12
      Timeout: 10
      Environment:
        Variables:
          TELEGRAM_BOT_TOKEN: !Ref BotToken
          HITL_ALLOWED_USERS: "123456789"
          HITL_SECRET: !Ref HitlSecret
          HITL_WEBHOOK_SECRET: !Ref WebhookSecret
          HITL_DB: /tmp/hitl.sqlite  # isolated demo only
```

- Warm containers reuse one `TelegramWebhook`, so setup happens once.
- `/tmp` is per-instance and ephemeral. Separate invocations can see different databases. SQLite on EFS is unsupported.
- For durable approvals, use a shared transactional store implementation or run the listener and waiter on [one host](OPERATIONS.md).
- A Function URL must be public; the secret header is the authentication.

## 5. Vercel

```python
# api/telegram.py
from hitlgate.serverless.vercel import Handler

class handler(Handler):  # noqa: N801 - Vercel looks for this name
    pass
```

Set `HITL_DB=/tmp/hitl.sqlite` in the project environment. Vercel's filesystem is
per-instance and ephemeral, so this is suitable for a demo or for a waiter that
lives in the same warm instance. Do not treat it as an audit store.

`handle(method, headers, body)` in the same module is framework-free and can be
wrapped by Flask/FastAPI if you prefer.

## 6. Cloudflare Workers

Cloudflare's Python runtime (Pyodide) has no `sqlite3` and no unrestricted
sockets. Use a Worker as a **front door** that verifies the secret and forwards
to an origin that owns a durable store:

```js
export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response("method", { status: 405 });
    const secret = request.headers.get("x-telegram-bot-api-secret-token");
    if (secret !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("forbidden", { status: 403 });
    }
    const upstream = await fetch(env.HITL_ORIGIN + "/telegram/webhook", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-telegram-bot-api-secret-token": env.TELEGRAM_WEBHOOK_SECRET,
      },
      body: await request.text(),
    });
    return new Response(await upstream.text(), { status: upstream.status });
  },
};
```

`hitlgate.serverless.cloudflare.handle(...)` runs the same core with a memory
store, for a smoke test in a Python-capable runtime. It is not a durable
deployment. D1 support means implementing `StoreProtocol` with conditional
writes and a `processing_update` context that commits the update claim, decision and event together.

## 7. Docker / any ASGI host

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir -e .
ENV HITL_DB=/data/hitl.sqlite
CMD ["uvicorn", "hitlgate.serverless.asgi:app", "--host", "0.0.0.0", "--port", "8080"]
```

Mount `/data` if you want the database to survive the container. Put the service
behind HTTPS (the platform's load balancer is fine); Telegram refuses plain HTTP.

## 8. Deployment checklist

1. Stop polling before registering the webhook to avoid a `409 Conflict`.
2. `curl https://bot.example.com/health` returns `{"ok": true}`.
3. A POST without the secret header returns `401`; with a wrong one, `403`.
4. Register the webhook with the same secret as the receiver. Keep the command output private.
5. Run `hitl doctor --mode webhook --json` or `hitlgate.doctor(settings, mode="webhook")` on the receiver. Set `HITL_PUBLIC_URL` to check the exact URL. Check custom stores separately.
6. Approve once: the prompt is rewritten and the caller resumes.
7. Replay the same `update_id` with `curl`: `200`, no second decision.
8. Let one request expire: status `expired`, reason `timeout`.
9. `hitl verify-chain` returns `chain ok` after the smoke test.
