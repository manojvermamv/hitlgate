# Architecture

The short version: **state is in a store, the channel is replaceable, updates
funnel through one pure handler, and everything fails closed.**

```
        caller (script, agent, CI job, CLI)
                    |
                    v
   +------------------------------------+
   |  Gateway         (hitlgate/gateway) |   create -> send -> wait -> decision
   +------------------------------------+
        |            |            |
        v            v            v
   Store         AuditLog     Channel (protocol)
   SQLite        JSONL           |
   requests      append-only     +--> TelegramChannel
   events                        |      polling.py | webhook.py
   updates                       +--> FakeChannel
   meta                          +--> (later: console, Slack, email)

   Inbound: raw update -> handle_update() -> handle_press()/handle_text()
                         -> store (atomic claim) -> channel.apply(result)
```

Nothing in `core/` imports `httpx` or mentions Telegram. Swapping the channel or
the store changes no state logic.

---

## 1. Layers

| Package | Job | May import |
|---|---|---|
| `hitlgate/core` | Domain: models, state machine, store, tokens, rendering, audit, the update handler, borrowed helpers | stdlib only |
| `hitlgate/channels/base.py` | `Channel` protocol, `Capabilities`, `InteractiveChannel` | `core` |
| `hitlgate/channels/telegram` | Bot API client, parsing, keyboards, polling and webhook runners | `core`, `httpx` |
| `hitlgate/stores` | `StoreProtocol` plus SQLite/Memory implementations and `open_store` | `core` |
| `hitlgate/gateway.py` | Orchestration: create, send, wait, resolve, expire, cancel | `core` |
| `hitlgate/update.py` | Public `handle_update`; the only inbound entry point | `core` |
| `hitlgate/serverless` | ASGI, Lambda, Vercel, Cloudflare adapters | channels, stores |
| `hitlgate/sdk` | `Client` / `AsyncClient`: gateway + running poll and reaper threads | everything |
| `hitlgate/cli.py` | `hitl` command: same core, no different code path | `sdk` |

`hitlgate/transports` is a compatibility shim for the pre-channel names. The
dependency arrow only ever points down.

---

## 2. The state machine

```
                resolve            +-----------+
   +------------------------------->| resolved  |
   |                                +-----------+
   |                                +-----------+
 open --expire-------------------> | expired   |   (timeout = deny)
   |                                +-----------+
   |                                +-----------+
   +--cancel----------------------> | cancelled |
                                    +-----------+
```

Pure functions in `core/state.py`; the store enforces the same rule in SQL:

```sql
UPDATE requests SET status='resolved', ... WHERE id=? AND status='open'
```

`rowcount == 1` means this caller won. `rowcount == 0` means the request was
already terminal — a duplicate tap, a replayed webhook or a second process cannot
change it. **The store is the source of truth; the in-memory `threading.Event` is
only a wake-up.**

Terminal states never move. The request can be decided once even if Telegram delivers the same update more than once. This guarantee does not cover outbound delivery or execution by the caller.

---

## 3. Data model

`requests` — one row per question:

| column | meaning |
|---|---|
| `id` | 12 hex chars, shown to the human as `#a31de161fbb4` |
| `kind` | `approval` or `question` |
| `prompt`, `options`, `context` | what the human sees (options/context as JSON) |
| `source` | who asked (`deploy-script`, `agent`, `cli`, ...) — scopes idempotency |
| `chat_id`, `actor_id` | where it was sent, who is allowed to answer (nullable) |
| `status`, `version` | `open` / `resolved` / `expired` / `cancelled`, incremented per change |
| `fingerprint` | SHA-256 over RFC 8785 canonical JSON of prompt+options+context |
| `token_hash` | SHA-256 of the one-time token; the token itself is never stored |
| `idempotency_key` | unique per `(source, key)` |
| `input_type`, `input_value` | typed answers: `text`, `number`, `rating`; the reply |
| `confirm_at`, `confirm_by`, `confirm_option` | first press of a `confirm=True` option |
| `details_url` | optional link shown with the prompt |
| `expires_at`, `decided_at`, `decision`, `message_id`, `outcome` | lifecycle |

`events` — append-only, hash-chained:

```
hash_n = sha256(hash_{n-1} || sorted_json({r, t, d, actor, at}))
```

`verify_chain()` recomputes the whole chain. `hitl verify-chain` exposes it. It
is cheap tamper evidence, not a distributed ledger: someone with write access to
the DB can rewrite the whole chain. It catches "a row was edited behind the
app's back", which is the realistic failure.

`updates` — the webhook/poll dedupe table: `(update_id primary key, at)`,
pruned after seven days.

`meta` — small key/value state: Telegram poll `offset`, and future backend
bookkeeping.

Two unique indexes do real work:

- `ux_requests_token` — a token belongs to at most one request.
- `ux_requests_idem(source, idempotency_key)` — a retried job joins the first
  request only when the full fingerprint matches. Changed requests conflict.

---

## 4. Request lifecycle

```
caller                gateway                   channel              human
  |                      |                          |                    |
  |-- ask(prompt) ------>|                          |                    |
  |                      |-- INSERT (open) -------->|                    |
  |                      |-- send(request, token) -->|-- sendMessage ---->|
  |                      |                          |                    |
  |  (blocked on Event)  |                          |                    |
  |                      |<--- handle_update -------|<- callback_query --|
  |                      |   claim update_id        |                    |
  |                      |   verify token/user/chat |                    |
  |                      |   UPDATE ... WHERE open  |                    |
  |                      |-- close(decision) ------>|-- editMessage ---->|
  |<---- Decision -------|                          |                    |
  |                      |                          |                    |
  |-- record_outcome --> |  (did it actually work?) |                    |
```

`ask()` blocks on an Event **and** re-reads the row every 0.5 s. That second
read is what lets another process decide: an idempotent retry joining the same
request, a CLI `cancel`, or a webhook in a different container.

For a process that cannot block (a serverless function), `submit()` creates and
delivers the request and returns it; `wait_for(id)` blocks later. The webhook
decides in between. `get(id)` and `cancel(id)` always work without a waiter.

For typed questions without buttons, the Telegram channel sends `reply_markup={"force_reply": true}`. Telegram accepts one markup object, so an inline keyboard takes precedence when options are present. Both polling and webhooks still match the reply to an open question by chat ID and original message ID, then check the sender and expiry. ForceReply only affects the input interface.

A shorter local wait returns open with `wait_timeout`. At request expiry the waiter wakes with no result, re-reads the row, and if it is
still `open` writes `expired` (option defaults to `deny`) then rewrites the
message to "Expired with no answer. Denied by timeout."

---

## 5. Security model

Telegram is trusted for **identity**, never for **authority**.

A press is accepted only if **all** of these hold, in this order:

1. `callback_data` parses as `hg1:<token>:<index>:<sig>` and the HMAC over
   `token:index` matches (`core/tokens.py`). This rejects flipped indexes,
   swapped tokens and invented payloads before any DB lookup.
2. A request exists for `sha256(token)`.
3. The request is still `open`; terminal states answer "Already resolved."
4. `now < expires_at`; otherwise it is expired on the spot.
5. `chat_id` equals the chat the prompt was sent to.
6. If the request is assigned, `actor_id` matches the assignee.
7. `actor_id` is in `HITL_ALLOWED_USERS`.
8. For `confirm=True`, the first eligible press only records `(actor, option, time)`;
   the same person must press again inside `HITL_CONFIRM_WINDOW`.

Anything else is refused with a toast and logged (`not_allowed`, `wrong_chat`,
`wrong_actor`). The waiter is **not** woken, so the prompt stays live for the
right person.

Webhook-specific rules, all enforced in `channels/telegram/webhook.py`:

- `X-Telegram-Bot-Api-Secret-Token` is compared with `hmac.compare_digest`
  **before** the body is parsed. Missing → 401, wrong → 403. An empty configured
  secret rejects everything.
- `update_id` is claimed atomically (`INSERT OR IGNORE`), so Telegram's retries
  and two racing instances cannot both decide.
- `answerCallbackQuery` is called for every callback, including ignored ones.
- The endpoint returns quickly and returns 200 for handled/ignored/replayed
  updates. Malformed JSON returns 400 and a failed transaction returns 503.

Other properties:

- **Tokens** are 12 random URL-safe chars, stored only as SHA-256, single use
  by virtue of the conditional UPDATE. They appear in `callback_data`, which is
  signed and capped at 64 bytes.
- **Secrets** come from the environment only. `HITL_SECRET` defaults to a
  SHA-256 of the bot token + a fixed prefix, so a missing secret is never a
  crash. `HITL_WEBHOOK_SECRET` is derived from `HITL_SECRET` for the same reason.
- **Logs** pass through `TokenRedactingFilter` (borrowed from tg_gateway): bot
  tokens (`\d{8,10}:[A-Za-z0-9_-]{30,}`) and `sha256=<64 hex>` are replaced
  before a handler sees them. `redact_text()` applies the same rules to error
  strings returned to callers.
- **Audit** masks credential-shaped strings (`sanitize.py`, borrowed from
  phlegyas) and clips fields to 2 KB/8 KB lines, then appends with one
  `os.write` on an `O_APPEND` fd opened `0600`. It never raises.
- **Deny only when oversized**: if the rendered prompt exceeds the channel's
  text budget (3800 chars by default; `capabilities.max_text_length - 296`), the
  only button offered is Deny. Without a denial option the gateway refuses delivery. A truncated action is never
  approvable. This is openalgo's rule, reimplemented.
- **URL buttons decide nothing.** An `Option` with `url` renders a link and has
  no callback; a forged press on it is refused.
- **Outbound traffic** is limited to the Bot API base URL (`HITL_API_BASE`,
  default `https://api.telegram.org`). Polling needs no inbound port; the
  webhook is opt-in and `https://`-only.
- **Chat binding**: a request defaults to `HITL_CHAT_ID`, falling back to the
  lowest allow-listed user id. There is no "send anywhere" path.

---

## 6. Concurrency

- **Two waiters, one request.** Each process can register a local event. Waiters also read the shared row every 0.5 seconds so they can observe decisions made by other processes.
- **One consumer per bot token.** Telegram permits a single `getUpdates`
  consumer while polling. Two processes polling the same token get `409
  Conflict`; run one gateway process (it can serve many callers) rather than two
  daemons, or switch to webhook mode and let the HTTP endpoint own the consumer.
- **Double press / replay.** `decide` is a conditional UPDATE; `claim_update` is
  an atomic insert. Exactly one caller wins regardless of threads, processes, or
  Telegram retries.
- **Poller + reaper.** `Client.start()` runs `channel.run_forever()` on one
  thread and `expire_due()` every second on another. Both are daemons and both
  swallow-and-log so a transient Telegram 5xx never kills the process.
- **SQLite.** WAL, `busy_timeout=5000`, short-lived connections. Writes are
  single statements or an explicit `BEGIN IMMEDIATE` transaction. For an inbound update, `processing_update` commits the claim, state transition and event together. Polling saves its next offset after commit. A crash between commit and the offset write can replay the update safely. Chat feedback is best effort.
- **MemoryStore.** One `RLock`; its check-and-set is the in-process equivalent
  of the SQL conditional write. It is not shared between processes.

---

## 7. Failure behaviour

| Failure | What happens |
|---|---|
| Connection setup or pool failure | Up to three attempts total with one- and two-second backoff. |
| Telegram 429 | Wait for `parameters.retry_after` (default one second). Stop when out of attempts or the delay exceeds 30 seconds. |
| Invalid credentials or explicit send rejection | Raise `ChannelError` without retrying the rejection. An open prompt is cancelled and audited as `send_failed`. |
| Read/write failure, HTTP 408 or 5xx, or missing confirmation during a send | Raise `DeliveryUncertain` without resending. Cancel any still-open prompt and audit `delivery_uncertain`. A concurrent terminal decision remains final. |
| Edit fails after a decision | Log warning, keep the decision. Editing is cosmetic. |
| Poller dies | Thread logs and restarts the loop with exponential backoff. |
| Reaper dies | Thread logs and continues. |
| Process restarts mid-wait | On restart, `expire_due` closes stragglers; a press still resolves via the DB. |
| Two processes decide at once | `UPDATE ... WHERE status='open'` — one wins, the other gets "Already resolved." |
| Telegram retries a webhook | `claim_update` says "seen"; `200` returned, no second decision. |
| Webhook secret missing/wrong | `401`/`403` before parsing; nothing is recorded. |
| Human never answers | `expired`, approval false, CLI exit 4. A shorter local wait also exits 4 but leaves the request open. |
| Bad/forged callback | Refused before any DB access. |
| Prompt too long | Deny only when available. Oversized typed questions and prompts without denial fail before sending. |

The send policy covers `sendMessage`, `sendPhoto` and `sendDocument`, including multipart uploads. Other Bot API calls retain bounded transport retries. A message ID is needed to match typed replies or edit the prompt. If the response is lost, the original message can remain visible. See [operator recovery](docs/OPERATIONS.md#recover-from-uncertain-delivery).

---

## 8. Extension points

- **New channel**: implement `send/close/send_text/run_forever` plus
  `capabilities` (see `channels/base.py`). Console, Slack or email adapters need
  no core change. Add `parse_event`/`apply` to use the shared runners.
- **New store**: implement `StoreProtocol` (see `stores/base.py`) with atomic
  `decide` and a `processing_update` context that commits the claim with the decision. SQLite and memory are the shipped backends;
  Postgres/Redis/DynamoDB/D1 are the planned ones.
- **New decision shape**: `Option` carries `id`, `label`, `popup`, `alert`,
  `confirm`, `url` and `value`. `ask_text` is the same call with `input_type`.
- **New door**: REST (Phase 2) wraps `Gateway` exactly as the CLI does; MCP
  (Phase 3) wraps `submit`/`get`/`cancel`.
- **Decorator**: `require_approval(gateway, "Deploy {env}?")` turns any function
  into an approval-gated one and raises `ApprovalDenied`.

---

## 9. What is deliberately absent

- No public REST API, no per-source keys, no signed receipts yet (Phase 2).
- No network store yet; SQLite and memory only.
- No ORM, no migration framework (schema is created and columns are added
  idempotently).
- No retries around the *decision* — only around delivery.
- No multi-tenant router; one DB, one bot, one allow-list.
- No MCP server yet (Phase 3, planned).
