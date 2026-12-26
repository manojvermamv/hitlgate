# Serverless and webhook deployment

This page is for Telegram. Slack uses an outgoing connection and needs no webhook. See the [Slack guide](SLACK.md).

Polling is the default because it needs no public URL. A webhook exists for
environments that cannot hold a long-lived `getUpdates` loop: containers behind a
load balancer, AWS Lambda, Vercel, or any platform that already gives you HTTPS.

Both modes use the same handler to validate updates and write decisions to the selected store.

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

For multiple bots, use [named webhook profiles](#named-webhook-profiles). For a single bot, stop polling and run `hitl setup --mode webhook`. A missing registration is expected before the first switch. Supply the same settings to the receiver through its environment. Uvicorn does not load the CLI’s `.env.local` automatically.

Start the receiver behind HTTPS and make sure it can access the same SQLite file as the job. The `api` extra installs Uvicorn. From a uv checkout, run `uv run --extra api uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080`. For a published package, use `python -m pip install "hitlgate[api]"` or `uv add "hitlgate[api]"`.

```bash
python -m pip install ".[api]"  # from a checkout
uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080
```

Once the endpoint is reachable, run the following from the registration shell. Telegram can start delivering updates immediately.

```bash
hitl telegram mode webhook --url https://bot.example.com/telegram/webhook
hitl doctor --mode webhook --json
```

To return to polling, run `hitl telegram mode polling` to remove the registration, then `hitl serve`. A bot can use only one delivery mode at a time.

### Single-bot registration flags

| Flag | Effect |
|---|---|
| `--url` | Webhook URL; must be `https://`. Falls back to `HITL_PUBLIC_URL`. |
| `--secret` | `secret_token` sent to Telegram. Default: `HITL_WEBHOOK_SECRET`, which is derived from `HITL_SECRET` when unset. The server must use the same value. |
| `--drop-pending` | Discard updates queued while the bot was offline (`deleteWebhook` / `setWebhook`). |

`hitl telegram info` prints the bot identity from `getMe` and is a cheap way to
check that the token and network path work.

For a single bot, supply stable signing and webhook secrets through the deployment environment if they need to survive token rotation.

```dotenv
# Single-bot environment on the receiver and registration host
HITL_SECRET=...                       # HMAC key for buttons
HITL_WEBHOOK_SECRET=...               # 1-256 chars, A-Z a-z 0-9 _ -
HITL_PUBLIC_URL=https://bot.example.com/telegram/webhook
```

If you omit `HITL_WEBHOOK_SECRET`, hitlgate derives it from the signing key. A receiver without any effective secret rejects every request.

### Named webhook profiles

Use one deployment per registered webhook bot. ASGI, Lambda and Vercel accept the selected profile’s `/telegram/<name>` path and the original `/telegram/webhook`. For example, route `/telegram/releases` and `/telegram/staging` to their respective deployments. Each checks its own secret. The URL never selects credentials. Keep tokens out of URLs.

Supply `RELEASE_BOT_TOKEN` through the environment, then run `hitl bot add releases --mode webhook --token-env RELEASE_BOT_TOKEN`. Enter the public URL, such as `https://bot.example.com/telegram/releases`. The wizard can save a verified profile while reporting a missing registration. Confirm that it saved before continuing.

With the API extra installed, start the receiver with the same registry and token variable.

```bash
export HITL_BOT=releases
uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080
```

Once the receiver is reachable, run these commands from another shell with the same registry and credentials.

```bash
hitl --bot releases telegram mode webhook
hitl --bot releases doctor --json
```

Named profiles derive their own secrets from the selected token. They reject `--secret` and a `--url` that conflicts with the saved URL. For ASGI, Lambda and Vercel, set `HITL_BOT` and provide access to the same private `HITL_HOME` and persistent storage as the submitting job. Separate ephemeral filesystems cannot share approvals. Submit requests with `ask --submit`, then use `wait`. Polling profiles are rejected by the receiver.

To switch modes, stop the old consumer, run `hitl bot edit releases --mode polling`, then explicitly run `hitl --bot releases telegram mode polling`. Editing a profile alone never changes Telegram registration.

## 2. Endpoint contract

| Request | Response |
|---|---|
| `GET /health` | `200 {"ok": true}` |
| `POST /telegram/webhook`, no secret header | `401` |
| `POST /telegram/webhook`, wrong secret | `403` |
| `POST /telegram/webhook`, malformed JSON or missing/invalid `update_id` (must be a nonnegative integer) | `400` |
| `POST /telegram/webhook`, valid secret, handled or ignored | `200` |
| Body exceeds 1,000,000 bytes | `413` |
| Update could not be committed or a typed reply is awaiting its prompt ID | `503` |
| anything else | `404` / `405` |

The ASGI and Vercel HTTP handlers check the secret before reading the body. ASGI enforces the limit across chunks. The Vercel HTTP handler requires a valid `Content-Length` and returns `400` for malformed lengths or incomplete bodies.

1. Each receiver checks `X-Telegram-Bot-Api-Secret-Token` in constant time before parsing JSON.
2. SQLite commits the update ID, decision and event together. A transient `503` can also mean the sender is still saving the prompt ID for a fast typed reply. Allow Telegram to retry that update.
3. The runner attempts to acknowledge valid taps after the commit. A failed chat edit cannot roll back a recorded decision. Replays return `200` without deciding twice.


## 3. Who waits?

The receiver records decisions. The caller waits for them. Use a client with polling disabled when a webhook owns delivery. Entering a client context manager starts polling, so close the client explicitly.

```python
from hitlgate import Client

client = Client(start=False)
try:
    request = client.submit("Deploy?", timeout=900)
    decision = client.wait_for(request.id, timeout=900)
    if not decision.approved:
        raise SystemExit("Deployment blocked")
finally:
    client.stop()
```

A short-lived submitter can pass the request ID to a separate waiter using the same profile and store.

An inbound webhook retry replays an update ID. An outbound send with a lost response is different. On `DeliveryUncertain`, persist the request ID from the exception and check the stored state before invoking the job again. Use the same stable idempotency key for automatic retries of the same operation. See [delivery recovery](OPERATIONS.md#recover-from-uncertain-delivery).

The CLI follows the same pattern. In a shell with the correct profile selected, use the returned ID for the wait. Submission alone never establishes approval.

```bash
id=$(hitl ask "Deploy?" --submit --timeout 10m) || exit $?
hitl wait "$id" --timeout 10m || exit $?
```

The waiter checks the store every 0.5 seconds. With the built-in SQLite store, run the job and receiver on the same host with the same local file.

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

Register `https://your-deployment.example/api/telegram` for this file. The Vercel adapter accepts that path directly with the same secret checks as `/telegram/webhook`. The deployment selects the bot.

Set `HITL_DB=/tmp/hitl.sqlite` and `HITL_AUDIT_LOG=/tmp/audit.jsonl` in the project environment. Vercel's filesystem is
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
COPY pyproject.toml LICENSE NOTICE.md ./
COPY docs/PYPI.md ./docs/
COPY hitlgate/ ./hitlgate/
RUN pip install --no-cache-dir ".[api]"
ENV HITL_DB=/data/hitl.sqlite HITL_AUDIT_LOG=/data/audit.jsonl
CMD ["uvicorn", "hitlgate.serverless.asgi:app", "--host", "0.0.0.0", "--port", "8080"]
```

Mount `/data` if you want the database to survive the container. Put the service
behind HTTPS (the platform's load balancer is fine); Telegram refuses plain HTTP.

## 8. Deployment checklist

1. Stop polling before registering the webhook to avoid a `409 Conflict`.
2. `curl https://bot.example.com/health` returns `{"ok": true}`.
3. A POST without the secret header returns `401`; with a wrong one, `403`.
4. Register the webhook with the same secret as the receiver. Keep the command output private.
5. Run `hitl doctor --mode webhook --json` in the receiver environment. Set `HITL_PUBLIC_URL` for a single bot or `public_url` in the named profile to verify the exact URL. Check custom stores separately.
6. Approve once: the prompt is rewritten and the caller resumes.
7. Replay the same `update_id` with `curl`: `200`, no second decision.
8. Let one request expire: status `expired`, reason `timeout`, option `null`.
9. `hitl verify-chain` returns `chain ok` after the smoke test.
