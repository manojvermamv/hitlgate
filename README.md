<div align="center">

# hitlgate

### Stop and ask a human. From any script, agent, or CI job.

Self-hosted human-in-the-loop gateway. Telegram first. One SQLite file. No SaaS, no inbound port, no vendor lock-in.

![version](https://img.shields.io/badge/version-0.2.0-6f42c1)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/deps-httpx%20%2B%20stdlib-2ea44f)
![Telegram](https://img.shields.io/badge/Telegram-Bot%20API-26A5E4?logo=telegram&logoColor=white)
![Tests](https://img.shields.io/badge/tests-offline%20suite-2ea44f)
![License](https://img.shields.io/badge/license-MIT-blue)

[Why](#why-hitlgate) · [Install](#install) · [Quick start](#quick-start-python) · [Cheatsheet](#cheatsheet) · [Three doors](#three-doors) · [Security](#how-it-stays-safe) · [Docs](#documentation)

</div>

---

## Why hitlgate

An agent that can run `rm -rf` should not be able to run it alone at 2 a.m. It needs to stop and ask.

Most approval tools are either a web stack you have to host and expose, or a SaaS that becomes a dependency on your control plane. **hitlgate is the thinnest thing that makes “stop and ask a person” a one-line call:**

```python
from hitlgate import Client

with Client() as hitl:
    d = hitl.ask("Deploy api 2.18.0 to prod?", context={"diff": diff})
    if not d.approved:
        raise SystemExit("not approved")
```

Approve, deny, custom buttons, a clock. **Timeout means no.** An unanswered prompt is a denied prompt.

<table>
<tr>
<td width="33%" valign="top">

**🧠 Blocks, correctly**<br>
`ask()` waits and returns a typed `Decision`. No queue polling, no callback spaghetti in your code.

</td>
<td width="33%" valign="top">

**🔒 Fails closed**<br>
An expired request cannot authorize anything. Invalid taps leave the decision unchanged. Oversized requests allow only denial or fail before sending.

</td>
<td width="33%" valign="top">

**📡 Outbound by default**<br>
Polling only dials `api.telegram.org`. No port to open, no TLS certificate, no public URL.

</td>
</tr>
<tr>
<td width="33%" valign="top">

**🧾 Auditable**<br>
SQLite commits each decision with its hash-chained event. A masked JSONL log provides additional diagnostics.

</td>
<td width="33%" valign="top">

**🧩 Swappable**<br>
`Channel` and `Store` protocols keep Telegram and SQLite replaceable. A fake channel runs the whole test suite offline.

</td>
<td width="33%" valign="top">

**⚡ One decision path**<br>
Polling, webhook, Lambda, Vercel and ASGI all call the same pure `handle_update()`.

</td>
</tr>
</table>

> [!TIP]
> - **Approvals, not chat:** use `ask()` for approve/deny and `ask_text()` for a typed reply.
> - **Buttons are data:** popups, alerts, confirm-to-press, links and structured values live on `Option`.
> - **Parallel jobs:** follow the [single-host setup and upgrade guide](docs/OPERATIONS.md). Telegram allows one `getUpdates` consumer per token.

> [!NOTE]
> `hitlgate` is a library and CLI today. The REST API with `X-API-KEY`, signed receipts and network stores are Phase 2. MCP and agent adapters are Phase 3. See [Roadmap](#roadmap).

---

## At a glance

| What | Value |
|---|---|
| Doors | Python import, CLI, shell / CI |
| Channel | Telegram Bot API (polling or signed webhook) |
| Stores | SQLite (default), in-memory |
| Decisions | Approve / deny, custom options, typed text, structured values |
| Runtime | Python 3.11+; `httpx` + standard library |
| Tests | Offline tests, no token and no network |
| License | MIT |

- One process, one SQLite file, one bot token.
- Every button is signed and bound to one request.
- Every press is checked against chat, assignee and allow-list.
- Every terminal state is absorbing: a double tap or replayed webhook cannot decide twice.

---

## Install

**Requirements:** Python 3.11 or newer, a Telegram bot token from [@BotFather](https://t.me/BotFather), and your numeric Telegram id from [@userinfobot](https://t.me/userinfobot).

```bash
git clone https://github.com/<you>/hitlgate.git
cd hitlgate
python -m venv .venv
```

```powershell
# Windows
.venv\Scripts\Activate.ps1
pip install -e .
```

```bash
# Linux / macOS
source .venv/bin/activate
pip install -e .
```

Press **Start** in your bot’s Telegram chat, then run `hitl setup`. The wizard asks for your token and approver IDs, confirms before saving to `.env.local`, and checks the connection.

For manual setup, copy `.env.sample` to `.env.local` and set `TELEGRAM_BOT_TOKEN` and `HITL_ALLOWED_USERS`.

> [!IMPORTANT]
> `.env` in this repository is a **placeholder file** committed on purpose, so a clone lists every setting it needs. Never put a real bot token in a tracked file: put real values in `.env.local` (git-ignored) or the environment. `scripts/check_secrets.py` runs from `.githooks/pre-commit` and refuses a commit that contains a live credential.

Enable the guard once per clone:

```bash
git config core.hooksPath .githooks
```

Run `hitl doctor` to [check your setup](docs/OPERATIONS.md#diagnose-setup) without sending a message.

---

## Quick start: Python

For Python examples, export the environment variables or explicitly load the ignored file before creating a client.

```python
from pathlib import Path
from hitlgate import load_env_file

load_env_file(Path(".env.local"))
```

### Approve or deny

```python
from hitlgate import Client

with Client() as hitl:
    d = hitl.ask(
        "Delete the staging database?",
        context={"rows": 1_204_331, "backup": "s3://backups/2026-12-13"},
        timeout=600,
    )

    if d.approved:
        print("approved by", d.actor_name or d.actor_id)
    else:
        print("denied:", d.reason or d.option)
```

### Ask for a typed answer

```python
with Client() as hitl:
    d = hitl.ask_text("Which incident id should I attach?", timeout=600)
    print(d.value)   # trimmed reply, up to 2000 characters
```

Telegram opens the reply box automatically for text, number and rating questions without buttons using [ForceReply](https://core.telegram.org/bots/api#forcereply). If you dismiss it, choose **Reply** on the original question. Standalone messages are ignored. Questions with buttons keep their keyboard and require a manual **Reply** for typed answers.

### Build your own controls

```python
from hitlgate import Client, Option

with Client() as hitl:
    d = hitl.ask(
        "Rotate the production signing key?",
        options=[
            Option("approve", "Rotate now", popup="Rotation approved", alert=True,
                   value={"scope": "prod", "kid": "k-2026-12"}),
            Option("later", "In an hour", popup="Later selected"),
            Option("runbook", "Open the runbook", url="https://runbooks/rotate"),
            Option("deny", "Deny", confirm=True),
        ],
        details_url="https://ci.example.com/builds/941",
    )

    print(d.option)   # "approve"
    print(d.value)    # {"scope": "prod", "kid": "k-2026-12"}
```

---

## Cheatsheet

| I want to … | Python | CLI |
|---|---|---|
| Set up the bot | `hitlgate.setup()` | `hitl setup` |
| Check readiness | `hitlgate.doctor()` | `hitl doctor` |
| Ask for approval | `hitl.ask("Deploy?")` | `hitl ask "Deploy?" --timeout 10m` |
| Ask for text | `hitl.ask_text("Incident id?")` | `hitl ask "Incident id?" --text` |
| Custom buttons | `hitl.ask(prompt, options=[...])` | `hitl ask prompt --option eu="EU" --option deny="Deny"` |
| Structured choice | `Option("eu", "EU", value={"region": "eu-west-1"})` | JSON context: `--context deploy.json` |
| Send without blocking | `hitl.submit(prompt)` | `hitl ask prompt --submit` |
| Wait for a submitted request | `hitl.wait_for(request_id)` | `hitl wait <id> --timeout 10m` |
| Inspect one request | `hitl.get(request_id)` | `hitl get <id> --json` |
| List open requests | `hitl.pending()` | `hitl pending --json` |
| Cancel an open request | `hitl.cancel(request_id)` | `hitl cancel <id>` |
| Send a plain message | `hitl.send_message("Build 941 is green.")` | `hitl send "Build 941 is green."` |
| Send a screenshot or file | `hitl.send_photo("shot.png", "diff")` | — |
| Verify the audit chain | `hitl.store.verify_chain()` | `hitl verify-chain` |
| Switch to polling | `TelegramChannel.use_polling()` | `hitl telegram mode polling` |
| Switch to webhook | `TelegramChannel.use_webhook(url)` | `hitl telegram mode webhook --url https://...` |
| Show the bot identity | `BotApi.get_me()` | `hitl telegram info` |

`request_approval(...)` and `ask_human(...)` are aliases for `ask(...)`, for call sites that read better that way.

The whole loop in one block:

```python
from hitlgate import Client, Option

with Client() as hitl:
    d = hitl.ask(
        "Promote build 941 to production?",
        options=[
            Option("approve", "Promote", value={"build": 941}),
            Option("hold", "Hold", popup="Nothing changed."),
        ],
        timeout=600,
    )

    print(d.request_id, d.status, d.option, d.approved)

    if d.approved:
        # After the executor reports a known result, for example a failure
        hitl.record_outcome(d.request_id, {"ok": False})
        print("audit chain ok:", hitl.store.verify_chain())
```

Timeout and cancellation leave `d.approved` false. A stranger’s tap leaves the request open. Only the exact ID `approve` authorizes execution. A saved approval alone says nothing about the job’s outcome.

---

## Three doors

### 1. Python

```python
from hitlgate import Client

with Client() as hitl:
    decision = hitl.ask("Ship to production?")
```

Use `AsyncClient` inside asyncio. The blocking work runs on a worker thread, so the event loop stays responsive.

### 2. CLI

```bash
hitl ask "Deploy to staging?" --timeout 10m --json
hitl pending
hitl get a31de161fbb4
hitl cancel a31de161fbb4
```

Every command uses the same core as the Python API. Read-only commands work even with a half-filled `.env`.

### 3. Shell / CI

```bash
#!/usr/bin/env bash
set -euo pipefail

hitl ask "Deploy ${TAG} to production?" --timeout 15m || exit $?

kubectl set image deployment/api api="registry/api:${TAG}"
```

**`hitl ask` exit codes**

| Code | Meaning |
|---:|---|
| `0` | Explicit approval, a typed answer, or a new or existing request ID from `--submit` |
| `1` | Runtime / delivery error |
| `2` | Bad usage or configuration |
| `3` | Any button choice except `approve` |
| `4` | Request expired or local wait ended |
| `5` | Cancelled |

Gate CI only with button-based approvals. A local wait can exit 4 while the request remains open.

### If Telegram delivery is uncertain

If Telegram receives a prompt but its response is lost, sending again can create two visible prompts. hitlgate stops sending after an ambiguous failure. The CLI exits 1 and prints the request ID and a `hitl get` command to stderr. Check the saved state and the job before starting another request.

Python callers can catch `DeliveryUncertain`, a subclass of `ChannelError`. For a prompt, `exc.request_id` identifies the original request. An open request is cancelled with reason `delivery_uncertain`. A decision already recorded by another process is preserved. A stale Telegram message can remain visible. See [delivery recovery](docs/OPERATIONS.md#recover-from-uncertain-delivery).

---

## Decisions and custom controls

`Decision` is a dataclass:

| Field | Meaning |
|---|---|
| `request_id` | The request this answers; use it with `record_outcome` or `get` |
| `status` | `resolved`, `expired`, `cancelled` or `open` after a local wait ends |
| `option` / `label` | Which button, and its text |
| `actor_id` / `actor_name` | Who pressed it, from Telegram |
| `at` | Epoch seconds |
| `reason` | `timeout`, `cancelled`, … |
| `value` | Text answer or structured option value |
| `approved` | `True` only if resolved to the explicit `approve` ID |

A button is an `Option`:

- **`popup`** is shown after the press. **`alert=True`** shows a modal instead of a toast.
- **`confirm=True`** makes the same person press the same button twice within `HITL_CONFIRM_WINDOW` seconds (default 120). The first press only says “press again”; the request remains open.
- **`url`** renders a link button. It never produces a callback, so it cannot decide anything.
- **`value`** travels back in `Decision.value`; use it for structured choices.
- **`details_url`** adds an optional link to the prompt.

Plain messages use the same channel, with link buttons and media:

```python
hitl.send_message("Build 941 is green.", buttons=[
    Option("logs", "Open logs", url="https://ci.example.com/941"),
])
hitl.send_photo("artifacts/before-after.png", "staging vs prod")
hitl.send_document("build.log", "full build output")
```

Long text is chunked to the channel's limit; link buttons attach to the final chunk. `send_photo` and `send_document` accept an `https://` URL or a local path (uploaded as multipart). A plain message carries link buttons only: a button that decides something must belong to a request, where it can be signed and bound to one person.

---

## Polling or webhook

Long polling is the default and needs no inbound port:

```bash
hitl telegram mode polling
hitl serve
```

The CLI can switch the bot's mode because Telegram allows **one** update consumer per token:

```bash
hitl telegram mode webhook \
  --url https://bot.example.com/telegram/webhook

uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080
```

| Flag | Effect |
|---|---|
| `--url` | Webhook URL; must be `https://`. Falls back to `HITL_PUBLIC_URL`. |
| `--secret` | `secret_token` sent to Telegram. Defaults to `HITL_WEBHOOK_SECRET`, derived from `HITL_SECRET`. The server must use the same value. |
| `--drop-pending` | Discard updates queued while the bot was offline. |

Webhook rules that are enforced, not documented-and-hoped:

- `X-Telegram-Bot-Api-Secret-Token` is compared in constant time **before** the body is parsed. Missing → `401`, wrong → `403`.
- `update_id` is claimed atomically, so a Telegram retry never decides twice.
- The runner attempts to acknowledge valid callbacks, including replays, after the database commit.
- Ignored and committed updates return `200`. Failed transactions return `503` for retry.
- `https://` is required before `setWebhook` is called.
- Callback acknowledgements and message edits can wait on Telegram. A failed edit leaves the recorded decision intact.

Both modes feed one pure function:

```python
from hitlgate import handle_update

result = handle_update(update, store=store, settings=settings)
# result.press.toast / .replace_text / .changed
```

`handle_update` dedupes, parses and runs the state machine. It never performs I/O; the runner applies the result. Adapters for ASGI, AWS Lambda, Vercel and Cloudflare are in [docs/SERVERLESS.md](docs/SERVERLESS.md).

---

## Channels and stores

The core depends on two protocols, not on Telegram or SQLite:

| Protocol | Methods | Implementations |
|---|---|---|
| `Channel` | `send`, `close`, `send_text`, `run_forever`, `capabilities` | `TelegramChannel`, `FakeChannel` |
| `Store` | `create`, `get`, `decide`, `answer_text`, `claim_update`, `expire_due`, … | `Store` (SQLite), `MemoryStore` |

`Channel.capabilities` carries `max_text_length`, `max_buttons`, `callback_data_limit`, `can_edit_message` and `supports_text_reply`, so the gateway can shrink or refuse a prompt before the channel sees it.

Swap storage without touching call sites:

```python
from hitlgate import MemoryStore, open_store

store = open_store("data/hitl.sqlite")   # SQLite
store = open_store(":memory:")           # MemoryStore
```

SQLite commits the update claim, conditional decision and event together. Only one decision can win. Multiple callers can observe it, so the executor must prevent duplicate execution.

---

## How it stays safe

Telegram is trusted for **identity**, never for **authority**.

A press is accepted only if **all** of these hold, in this order:

1. `callback_data` parses as `hg1:<token>:<index>:<hmac>` and the signature matches. A flipped index, swapped token or invented payload fails before any database read.
2. A request exists for `sha256(token)`.
3. The request is still `open`; terminal states answer “Already resolved.”
4. `now < expires_at`; otherwise it expires on the spot.
5. The press comes from the chat the prompt was sent to.
6. If the request is assigned, `actor_id` matches the assignee.
7. `actor_id` is in `HITL_ALLOWED_USERS`.
8. For `confirm=True`, the first eligible press only records `(actor, option, time)`; the same person must press again inside the window.

Anything else is refused with a toast and logged (`not_allowed`, `wrong_chat`, `wrong_actor`). The waiter is **not** woken, so the prompt stays live for the right person.

Other properties:

- **One-time tokens.** 12 random URL-safe characters, stored only as SHA-256, consumed by a conditional update.
- **Signed buttons.** The token is signed and capped at 64 bytes of callback data.
- **No truncated approvals.** If the action does not fit the channel's text budget, only **Deny** is stored and offered. Oversized questions and prompts without a denial option fail before delivery.
- **Masked logs.** Bot tokens and `sha256=<64 hex>` are redacted before a handler sees them; credential-shaped strings are masked in the audit log.
- **Outbound traffic** is limited to the Bot API base URL (`HITL_API_BASE`, default `https://api.telegram.org`).
- **Chat binding.** A request defaults to `HITL_CHAT_ID`, falling back to the lowest allow-listed user id. There is no “send anywhere” path.

---

## Examples

| File | Shows |
|---|---|
| [`examples/plain_script.py`](examples/plain_script.py) | The whole flow offline, with a fake human |
| [`examples/custom_popup.py`](examples/custom_popup.py) | Popups, alerts, confirm-to-press, link buttons, typed values, text answers |
| [`examples/agent_tool_approval.py`](examples/agent_tool_approval.py) | `@require_approval` around an agent tool; deny then approve |
| [`examples/cli_shell.sh`](examples/cli_shell.sh) / [`cli_shell.ps1`](examples/cli_shell.ps1) | CI-style gating with exit codes |
| [`examples/manual_e2e.py`](examples/manual_e2e.py) | Five checks against a real bot |

The first three run with no token and no network:

```bash
python examples/plain_script.py
python examples/custom_popup.py
python examples/agent_tool_approval.py
```

Set `HITL_REAL=1` on the agent example to use your real bot.

---

## Good to know

- **Timeout means denial.** An unanswered prompt is closed as `expired` with `reason="timeout"`; `d.approved` is `False`. Branch on `approved`, not on whether a reply arrived.
- **One consumer per bot token.** Two `getUpdates` loops on the same token get `409 Conflict` from Telegram. `use_polling()` deletes the webhook first, and `hitl telegram mode ...` flips the bot between modes for every process that shares the token.
- **A mode switch lives on Telegram's side.** `hitl telegram mode webhook` calls `setWebhook`; the server you deploy must derive the same `secret_token`, or it answers `403` to every update.
- **`.env` is a tracked template.** Keep placeholders there, put real values in `.env.local` (git-ignored) or the environment, and the `pre-commit` hook stops a token from being committed.
- **The webhook secret is derived, not stored.** `HITL_WEBHOOK_SECRET` if set, else `sha256("hitlgate-webhook:" + HITL_SECRET)[:48]`. `--secret` overrides it for one CLI run only.
- **Typed answers** are trimmed strings of up to 2000 characters. Numbers must be finite and ratings must be integers from 1 to 5. Validate application-specific constraints separately.
- **Confirm needs the same person twice.** The first press of a `confirm=True` option records only `(actor, option, time)`; the second must land inside `HITL_CONFIRM_WINDOW` seconds (default 120).
- **Serverless storage is the weak spot.** A Vercel `/tmp` SQLite file is per-instance and disappears between invocations, and Cloudflare's Python runtime has no `sqlite3`. A shared store is Phase 2; see [docs/SERVERLESS.md](docs/SERVERLESS.md) for what each host can honestly do.
- **A plain message cannot decide.** Buttons on `send_message` are links only; a decidable button must belong to a signed request, where it is bound to one chat and one person.

---

## Run the tests

```bash
pytest
```

**Offline suite without a bot token**

- state machine: every terminal state is absorbing;
- tokens: randomness, HMAC round-trip, flipped index, swapped token, wrong secret, garbage;
- store: idempotency per source, conditional decide, expiry, cancel, tamper detection in the event chain, concurrent double press;
- memory store: same contract as SQLite, first-writer-wins claims;
- delivery: pre-send retries, rate limits, lost responses, stale prompts and CLI error reporting;
- gateway: approve, deny, timeout-is-deny, non-allow-listed user, assigned user, wrong chat, double press, press after expiry, cancel, idempotent retry, oversized → deny-only, a decision made by another process, empty allow-list;
- typed decisions: text replies, popup/alert, confirm-to-press, option values, URL buttons, channel text budgets, chunking, media dispatch;
- updated handler: recorded Telegram fixtures, forged callbacks, replay dedupe, typed replies, expiry, unknown users;
- webhook: `401`/`403`/`400`, constant-time header check, HTTPS enforcement, ASGI routing and health;
- config: placeholder token/allow-list fail with a clear message, list parsing, secret derivation, read-only CLI commands work with a half-filled `.env`;
- render: chunk boundaries, 4096 limit, deny-only text;
- audit: masking, clipping, unwritable path, log redaction;
- CLI: durations, read-only commands, exit codes.

Then do the manual pass once against a real bot:

```bash
python examples/manual_e2e.py
```

It walks through approve → timeout → double tap → stranger → typed reply, and tells you which one failed.

---

## Configuration

The CLI checks environment variables, then `.env.local`, then `.env`. Python reads the environment unless you explicitly load a file.

| Variable | Default | Purpose |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | Bot token from `@BotFather` |
| `HITL_ALLOWED_USERS` | — | Comma-separated numeric Telegram ids allowed to approve |
| `HITL_CHAT_ID` | first allow-listed user | Where prompts are sent |
| `HITL_DB` | `data/hitl.sqlite` | SQLite state |
| `HITL_AUDIT_LOG` | `data/audit.jsonl` | Masked JSONL audit log |
| `HITL_SECRET` | derived from the bot token | HMAC key for button callback data |
| `HITL_TIMEOUT` | `600` | Default approval timeout, seconds |
| `HITL_CONFIRM_WINDOW` | `120` | Seconds allowed between the two presses of a `confirm=True` option |
| `HITL_WEBHOOK_SECRET` | derived from `HITL_SECRET` | Secret Telegram echoes in `X-Telegram-Bot-Api-Secret-Token` |
| `HITL_PUBLIC_URL` | — | Default `https://` URL for `hitl telegram mode webhook` |
| `HITL_POLL_TIMEOUT` | `25` | `getUpdates` long-poll seconds |
| `HITL_API_BASE` | `https://api.telegram.org` | Bot API base URL |
| `HITL_LOG_LEVEL` | `info` | `debug`, `info`, `warning` |

If `HITL_ALLOWED_USERS` is empty, `Gateway.ask` refuses to run: nobody could answer, so nothing is approvable. If `HITL_WEBHOOK_SECRET` is empty, the webhook rejects every request rather than accepting unsigned ones.

---

## Project layout

```text
hitlgate/
├── hitlgate/
│   ├── core/            models, state machine, store, tokens, render, audit, handle_update
│   ├── channels/        Channel protocol, FakeChannel, Telegram channel / polling / webhook
│   ├── stores/          StoreProtocol, SQLite and memory backends
│   ├── serverless/      ASGI, AWS Lambda, Vercel, Cloudflare adapters
│   ├── sdk/             Client and AsyncClient
│   ├── gateway.py       create → send → wait → decide
│   └── cli.py           `hitl` command
├── examples/            offline demos and the manual E2E
├── tests/               offline suite, fake channel, recorded Telegram fixtures
├── docs/SERVERLESS.md   deployment details and store caveats
├── ARCHITECTURE.md      layers, state machine, concurrency, failure behaviour
└── NOTICE.md            borrowed files, commits, licenses
```

---

## Documentation

| Document | Contents |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Layers, state machine, data model, concurrency, failure behaviour |
| [docs/SERVERLESS.md](docs/SERVERLESS.md) | Polling vs webhook, mode switching, store caveats, ASGI/Lambda/Vercel/Cloudflare |
| [NOTICE.md](NOTICE.md) | Borrowed files, exact commits, licenses, design references |
| [notes/research.md](notes/research.md) | Build-vs-borrow research and decisions |

---

## Roadmap

**Phase 1 — shipped**

- Channel-agnostic core with `Channel` and `Store` protocols.
- One pure `handle_update()` shared by polling and webhook runners.
- Signed, one-time buttons; typed decisions; confirm-to-press; popups and alerts.
- SQLite and memory stores; hash-chained audit; CLI and Python SDK.
- Serverless adapters and offline test suite.

**Phase 2 — planned**

- REST API with `X-API-KEY` and per-source keys.
- HMAC callbacks and signed receipts (`cryptography`).
- Network stores behind the existing `Store` protocol: Postgres, Redis, DynamoDB, D1.

**Phase 3 — planned**

- MCP server (`ask_human`, `get_approval`, `cancel_approval`).
- LangGraph and OpenAI Agents adapters.

---

## License

MIT, the full text is in [LICENSE](LICENSE). See [NOTICE.md](NOTICE.md) for borrowed files and upstream licenses.

Telegram is a trademark of Telegram FZ-LLC. This project is not affiliated with or endorsed by Telegram. It talks to the public Bot API only.

## Credits

Three small modules are borrowed, not reinvented, and each file carries its origin:

- `hitlgate/core/jcs.py` and `hitlgate/core/sanitize.py` from [stand-sure-org/phlegyas](https://github.com/stand-sure-org/phlegyas) at `de49cb3256905c8e1829d1023db0dda54edac0d6` (MIT).
- `hitlgate/core/logs.py`, adapted from the token-redacting filter in [nexteralabs/tg_gateway](https://github.com/nexteralabs/tg_gateway) at `9d2615a75d9122cf1f4fb826f01c61479ab57a7c` (MIT).

The one-time token, the `Messenger`-style channel protocol and the deny-when-truncated rule follow [marketcalls/openalgo](https://github.com/marketcalls/openalgo) (AGPL-3.0) as a design reference only; no code was copied. [NOTICE.md](NOTICE.md) lists every borrow, commit and license, plus the repos read for research.
