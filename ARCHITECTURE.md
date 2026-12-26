# Architecture

The short version: **state is in a store, the channel is replaceable, updates
funnel through one shared handler, and everything fails closed.**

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
   updates                       +--> SlackChannel
   meta                          |      socket.py (Socket Mode)
                                 +--> FakeChannel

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
| `hitlgate/channels/slack` | Web API client, Block Kit prompts, app manifest and Socket Mode runner | `core`, `httpx`, `websockets` (optional extra) |
| `hitlgate/stores` | `StoreProtocol` plus SQLite/Memory implementations and `open_store` | `core` |
| `hitlgate/registry.py` | Resolve named bot settings, isolate paths by bot ID and lock local listeners | config, stdlib |
| `hitlgate/gateway.py` | Orchestration: create, send, wait, resolve, expire, cancel | `core` |
| `hitlgate/update.py` | Public `handle_update`; the only inbound entry point | `core` |
| `hitlgate/serverless` | ASGI, Lambda, Vercel, Cloudflare adapters | channels, stores |
| `hitlgate/sdk` | `Client` / `AsyncClient`: gateway + running poll and reaper threads | everything |
| `hitlgate/cli.py` | `hitl` command: same core, no different code path | `sdk` |

The [bot registry](docs/OPERATIONS.md#registry-and-storage) resolves a name to ordinary `Settings` before the gateway starts. The verified Telegram bot ID determines the state directory. Separate stores keep polling offsets, Telegram update IDs, message references, idempotency keys and audit chains independent. Both single-bot and named clients use the same decision engine.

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
| `files` | name, path, size and SHA-256 of each previewed file |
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

Slack member and channel IDs are stored as text. A Slack message timestamp such as `1734567890.123456` is stored as the integer `1734567890123456`, so it stays exact.

`meta` stores the numeric Telegram bot ID or a SHA-256 fingerprint of the Slack bot token. Telegram also stores the next polling offset and time of the last processed update. SQLite binds the ID atomically on first channel use and rejects another bot. The listener reads its cursor before starting the polling thread.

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

For typed questions without buttons, the Telegram channel sends `reply_markup={"force_reply": true}`. Telegram accepts one markup object, so an inline keyboard takes precedence when options are present. Both polling and webhooks still match the reply to an open question by chat ID and original message ID, then check the sender and expiry.
An authorized reply can arrive before the sender saves the prompt ID. For the first 30 seconds after question creation, or until earlier expiry, an unmatched reply in that chat can trigger `DeliveryPending`. This rolls back the update claim. Polling waits half a second and retries without advancing the offset. The webhook returns `503` so Telegram can retry. Only an exact match can record an answer.

Slack questions use a text box inside the message, so the app needs no permission to read replies.

**Files.** `files=[...]` are fingerprinted before the request is stored. The channel re-reads each file, refuses changed bytes, delivers them all and only then posts the prompt. A failed upload, an expiry or a cancellation during the upload means no prompt is sent. After approval, the CLI and `require_approval` check the files again. In Slack, files are uploaded privately and then linked from an ordinary message, because Slack's direct channel sharing runs in the background and can land after the prompt.

A shorter local wait returns open with `wait_timeout`. At request expiry the waiter wakes with no result, re-reads the row, and if it is
still `open` writes `expired` (option defaults to `deny`) then rewrites the
message to "Expired with no answer. Denied by timeout."

---

## 5. Security model

The chat app is trusted for **identity**, never for **authority**.

A press is accepted only if **all** of these hold, in this order:

1. `callback_data` parses as `hg1:<token>:<index>:<sig>` and the HMAC over
   `token:index` matches (`core/tokens.py`). This rejects flipped indexes,
   swapped tokens and invented payloads before request lookup.
2. A request exists for `sha256(token)`.
3. The request is still `open`; terminal states answer "Already resolved."
4. The chat matches the destination. Once the message ID is stored, the tap must match it too.
5. If the request is assigned, the sender matches the assignee.
6. The sender is on the selected bot’s approver list.
7. The request has time remaining. An authorized press after the deadline expires the request.
8. For `confirm=True`, the first eligible press only records `(actor, option, time)`;
   the same person must press again inside `HITL_CONFIRM_WINDOW`.

Unauthorized taps leave the request unchanged. Message edits are restricted to the stored prompt location.

The channel runners and the store enforce these rules together. For Telegram webhooks:

- `X-Telegram-Bot-Api-Secret-Token` is compared with `hmac.compare_digest`
  **before** the body is parsed. Missing → 401, wrong → 403. An empty configured
  secret rejects everything.
- `update_id` is claimed atomically (`INSERT OR IGNORE`), so Telegram's retries
  and two racing instances cannot both decide.
- The runner attempts callback acknowledgments and edits after the transaction. Telegram delays can slow the HTTP response. A failed edit leaves the decision intact.
- Handled, ignored and replayed updates return 200. Malformed JSON returns 400. Oversized bodies return 413. A failed transaction or pending prompt reference returns 503.

For Slack, the WebSocket is authenticated by the app-level token. The runner commits a tap, then acknowledges it, then updates the message. An unsaved tap is never acknowledged, so Slack shows an error and the person can tap again. Prompts are raw text, so agent output cannot mention people or disguise links.

Other properties include the following.

- **Request tokens** contain 12 random URL-safe characters. The store saves their SHA-256 hashes. Signed callback data is capped at 64 bytes.
- **Credentials** come from single-bot settings or a named profile. A profile references an exported token variable or stores the token in the private registry. The token determines the default signing key, which determines the webhook secret. Rotation invalidates old buttons and requires webhook re-registration.
- **Logs** pass through `TokenRedactingFilter` (borrowed from tg_gateway): bot
  tokens, one-time Slack URLs and `sha256=<64 hex>` are replaced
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
- **API destination.** Named profiles use `https://api.telegram.org`. For a single bot, supply a trusted custom endpoint through the process environment or explicit SDK settings. The built-in file loader ignores `HITL_API_BASE`.
- **Chat binding.** The request stores its chosen destination. By default this is the configured chat or the lowest allowed user ID.

---

## 6. Concurrency

- **Two waiters, one request.** Each process can register a local event. Waiters also read the shared row every 0.5 seconds so they can observe decisions made by other processes.
- **One consumer per bot token.** A named polling client takes a local lock in the bot’s state directory, then checks for an existing webhook. The lock cannot coordinate other hosts or clients using a different directory. `serve --all` starts separate clients for polling profiles and skips webhooks. The receiver selects its profile at startup and checks the request path and secret against that profile.
- **Slack listeners.** Slack sends each tap to only one of an app's open connections. Run one listener per app, or share one database. The runner reconnects when Slack refreshes the connection.
- **Double press / replay.** `decide` is a conditional UPDATE; `claim_update` is
  an atomic insert. Exactly one caller wins regardless of threads, processes, or
  Telegram retries.
- **Poller + reaper.** `Client.start()` runs `channel.run_forever()` on one
  thread and `expire_due()` every second on another. Both are daemons and both
  swallow-and-log so a transient Telegram 5xx never kills the process.
- **SQLite.** WAL, `busy_timeout=5000`, short-lived connections. Writes are
  single statements or an explicit `BEGIN IMMEDIATE` transaction. For an inbound update, `processing_update` commits the claim, state transition and event together. Polling saves its next offset and timestamp after commit. A crash before the offset write can replay the update safely.
- **Idle bots.** Telegram can randomize update IDs after a week without updates. Polling omits the saved offset after six days or when its timestamp is missing. The extra day accounts for queued updates. Stored update IDs still prevent duplicate decisions.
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
| A file cannot be read, uploaded or has changed | Raise `ChannelError` before the prompt is sent. Nothing can be approved. |
| Slack connection drops | Reconnect with backoff. Taps made while disconnected are not queued. |
| Edit fails after a decision | Log warning, keep the decision. Editing is cosmetic. |
| Poller dies | Network failures retry with backoff. A terminated listener needs a process restart. |
| Expiry sweep fails | The reaper logs the error and retries on its next cycle. |
| Process restarts mid-wait | On restart, `expire_due` closes stragglers; a press still resolves via the DB. |
| Two processes decide at once | `UPDATE ... WHERE status='open'` — one wins, the other gets "Already resolved." |
| Telegram retries a webhook | `claim_update` says "seen"; `200` returned, no second decision. |
| Webhook secret missing/wrong | `401`/`403` before parsing; nothing is recorded. |
| Human never answers | `expired`, approval false, CLI exit 4. A shorter local wait also exits 4 but leaves the request open. |
| Bad/forged callback | Invalid signatures are ignored before request lookup. |
| Prompt too long | Deny only when available. Oversized typed questions and prompts without denial fail before sending. |

The send policy covers every Telegram send method, including uploads, and Slack's `chat.postMessage`. Other API calls retain bounded transport retries. A message ID is needed to match typed replies or edit the prompt. If the response is lost, the original message can remain visible. See [operator recovery](docs/OPERATIONS.md#recover-from-uncertain-delivery).

---

## 8. Extension points

- **New channel**: implement `send/close/send_text/run_forever` plus
  `capabilities` (see `channels/base.py`). A console, Discord or email adapter needs
  no core change. Set `max_file_size` and deliver `request.files` before
  the prompt to support previews. Add `resolve_chat` if a user ID must become a conversation ID, and
  `parse_event` to reuse `handle_update`.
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
- Profiles separate bot state within one trusted account. They do not isolate mutually untrusted tenants.
- No MCP server yet (Phase 3, planned).
