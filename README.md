<div align="center">

# hitlgate

### Stop and ask a human. From any script, agent, or CI job.

Self-hosted **human-in-the-loop** approval gateway for AI agents, scripts and CI, with approvals in Telegram or Slack. Preview files before you approve. Decisions stay in your own SQLite file, and no inbound port is needed.

[![PyPI version](https://img.shields.io/pypi/v/hitlgate?logo=pypi&logoColor=white&color=3775a9&cacheSeconds=3600)](https://pypi.org/project/hitlgate/)
[![Python versions](https://img.shields.io/pypi/pyversions/hitlgate?logo=python&logoColor=white&cacheSeconds=3600)](https://pypi.org/project/hitlgate/)
[![Install](https://img.shields.io/badge/pip%20install-hitlgate-3775a9?logo=pypi&logoColor=white)](https://pypi.org/project/hitlgate/)
[![Release workflow](https://github.com/manojvermamv/hitlgate/actions/workflows/release.yml/badge.svg)](https://github.com/manojvermamv/hitlgate/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/pypi/l/hitlgate?color=blue)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/manojvermamv/hitlgate?style=flat&logo=github)](https://github.com/manojvermamv/hitlgate/stargazers)
[![Last commit](https://img.shields.io/github/last-commit/manojvermamv/hitlgate?logo=github)](https://github.com/manojvermamv/hitlgate/commits/main)
![Telegram](https://img.shields.io/badge/Telegram-Bot%20API-26A5E4?logo=telegram&logoColor=white)
![Slack](https://img.shields.io/badge/Slack-Socket%20Mode-4A154B)
![Base dependencies](https://img.shields.io/badge/base-httpx%20%2B%20stdlib-2ea44f)

```sh
pip install hitlgate        # or: uv add hitlgate  ·  uv tool install hitlgate
```

[Why](#why-hitlgate) · [Install](#install) · [Quick start](#quick-start-python) · [Cheatsheet](#cheatsheet) · [Usage](#six-entry-points) · [Security](#how-it-stays-safe) · [Docs](#documentation)

</div>

---

## Why hitlgate

An agent that can run `rm -rf` should not be able to run it alone at 2 a.m. It needs to stop and ask.

Most approval tools are either a web stack you have to host and expose, or a SaaS that becomes a dependency on your control plane. **hitlgate is the thinnest thing that makes “stop and ask a person” a one-line call:**

```python
from hitlgate import Client

with Client() as hitl:
    d = hitl.ask("Deploy api 2.18.0 to prod?", context={"build": 941})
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
hitlgate only dials out to Telegram or Slack. No port to open, no TLS certificate, no public URL.

</td>
</tr>
<tr>
<td width="33%" valign="top">

**🧾 Auditable**<br>
SQLite commits each decision with its hash-chained event. A masked JSONL log provides additional diagnostics.

</td>
<td width="33%" valign="top">

**🧩 Swappable**<br>
`Channel` and `Store` protocols keep the chat app and the database replaceable. A fake channel runs the whole test suite offline.

</td>
<td width="33%" valign="top">

**⚡ One decision path**<br>
Telegram polling, webhooks and Slack all call the same `handle_update()`.

</td>
</tr>
</table>

> [!TIP]
> - **Approvals, not chat:** use `ask()` for approve/deny and `ask_text()` for a typed reply.
> - **Buttons are data:** popups, alerts, confirm-to-press, links and structured values live on `Option`.
> - **Parallel jobs** share [one listener per token](docs/OPERATIONS.md). For [multiple bots](docs/OPERATIONS.md#multiple-bots), run `hitl bot add prod`, then `hitl --bot prod doctor`.

> [!NOTE]
> `hitlgate` is a library and CLI today. The REST API with `X-API-KEY`, signed receipts and network stores are Phase 2. MCP and agent adapters are Phase 3. See [Roadmap](#roadmap).

---

## At a glance

| What | Value |
|---|---|
| Interfaces | Interactive setup, CLI, Python, shell / CI, webhooks, diagnostics |
| Channel | [Telegram](docs/TELEGRAM.md) (polling or signed webhook) or [Slack](docs/SLACK.md) (Socket Mode, no public URL) |
| Stores | SQLite (default), in-memory |
| Decisions | Approve / deny, custom options, typed text, structured values |
| File previews | Videos, images and documents shown before **Approve** |
| Runtime | Python 3.11+; `httpx` + standard library. Slack adds `websockets` |
| Tests | Offline tests, no token and no external network |
| License | MIT |

- One listener per Telegram bot or Slack app. A single process can serve multiple Telegram bots.
- Every decision button is signed and bound to one request.
- Every press is checked against chat, assignee and allow-list.
- Every terminal state is absorbing: a double tap or replayed webhook cannot decide twice.

---

## Install

Use Python 3.11 or newer. From a source checkout, run `python -m pip install .` in a virtual environment or `uv sync` and use `uv run hitl`.

Choose one installation method from PyPI.

| Use case | Install | Verify |
|---|---|---|
| pip in an active virtual environment | `python -m pip install hitlgate` | `hitl --version` |
| Existing uv project | `uv add hitlgate` | `uv run hitl --version` |
| Standalone CLI | `uv tool install hitlgate` | `hitl --version` |

For Slack, install `"hitlgate[slack]"` and run `hitl setup --channel slack`. Use a separate database for each Slack bot token.

Run `hitl doctor --mode local` to check storage without contacting a chat app. In a uv project, prefix CLI commands with `uv run`. For Python imports, install in your project environment.

**Then follow the setup guide for your channel: [Telegram](docs/TELEGRAM.md) or [Slack](docs/SLACK.md).**

For Telegram in short: create a bot with [@BotFather](https://t.me/BotFather), press **Start** in its chat and get your numeric ID from [@userinfobot](https://t.me/userinfobot). In a trusted directory, exclude `.env`, `.env.local` and `data/` from version control. Run `hitl setup` for one bot, copy [`.env.example`](.env.example) to `.env.local` for manual setup, or configure [named profiles](docs/OPERATIONS.md#multiple-bots).

---

## Quick start: Python

Export the settings or load the setup file before creating a client.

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

In Slack, type into the text box in the message. In Telegram, the reply box opens automatically for text, number and rating questions without buttons (including `options=[]`) using [ForceReply](https://core.telegram.org/bots/api#forcereply). If you dismiss it, choose **Reply** on the original question. Standalone messages are ignored. Questions with buttons keep their keyboard and require a manual **Reply** for typed answers.

### Preview files before approving

Pass `files` to let the approver watch the video or open the document first. Here an agent wants to post to YouTube with an account it already controls:

```python
from hitlgate import Client, require_approval

with Client() as hitl:
    @require_approval(hitl, "Publish “{title}” to YouTube?",
                      files_from=lambda video, thumbnail, title: [video, thumbnail])
    def publish(video, thumbnail, title):
        ...  # your upload code

    publish("final.mp4", "thumb.jpg", "Launch day")
```

The files arrive in the chat first. The prompt with **Approve** follows only after every file is delivered, and lists each name, size and SHA-256 prefix. If a file cannot be sent, nothing can be approved. Common videos and images show inline, and other types arrive as documents.

The decorator, `hitl ask --file` and `hitl wait` stop if a file changed after approval. With `ask()` or `submit()`, check `hitl.files_unchanged(request_id)` just before using the file.

Up to 10 local files, each up to 50 MB in Telegram or 100 MB in Slack. For a larger video, send a small preview copy and link the original with `details_url`. The change check covers only the files you pass. File names and contents are uploaded to the chat app unmasked and stay in the chat after the decision.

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
| Structured choice | `Option("eu", "EU", value={"region": "eu-west-1"})` | Python only |
| Send without blocking | `hitl.submit(prompt)` | `hitl ask prompt --submit` |
| Wait for a submitted request | `hitl.wait_for(request_id)` | `hitl wait <id> --timeout 10m` |
| Inspect one request | `hitl.get(request_id)` | `hitl get <id> --json` |
| List open requests | `hitl.pending()` | `hitl pending --json` |
| Cancel an open request | `hitl.cancel(request_id)` | `hitl cancel <id>` |
| Send a plain message | `hitl.send_message("Build 941 is green.")` | `hitl send "Build 941 is green."` |
| Show files before approval | `hitl.ask("Publish?", files=["final.mp4"])` | `hitl ask "Publish?" --file final.mp4` |
| Send a screenshot or file | `hitl.send_photo("shot.png", "diff")` | — |
| Verify the audit chain | `hitl.store.verify_chain()` | `hitl verify-chain` |
| Print the Slack app definition | — | `hitl slack manifest` |
| Switch Telegram to polling | `TelegramChannel.use_polling()` | `hitl telegram mode polling` |
| Switch Telegram to webhook | `TelegramChannel.use_webhook(url)` | `hitl telegram mode webhook --url https://...` |
| Show the Telegram bot identity | `BotApi.get_me()` | `hitl telegram info` |

On `Client` and `AsyncClient`, `request_approval()` and `ask_human()` behave like `ask()`. All three async methods start the listener on first use.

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

## Six entry points

| Task | Start here |
|---|---|
| Interactive setup | `hitl setup` for Telegram, `hitl setup --channel slack` for Slack, or `hitl bot add prod` for a named profile |
| CLI | `hitl --bot prod ask "Deploy?"` for a standalone request |
| Python SDK | Pass `BotRegistry.load().settings("prod")` to [`Client` or `AsyncClient`](docs/OPERATIONS.md#multiple-bots) |
| Shell / CI | Export `HITL_BOT=prod` and [submit and wait](docs/OPERATIONS.md#shared-jobs) when a listener is running |
| Webhooks | [Deploy a receiver](docs/SERVERLESS.md#named-webhook-profiles) for each webhook bot |
| Diagnostics | `hitl doctor` for the selected bot or `hitl doctor --all --json` for the registry |

Run `hitl bot list` to inspect local profiles and `hitl serve --all` to start their polling listeners. Named profiles and webhooks are for Telegram. Each bot uses the same approval engine with its own approvers, database and audit log.

**`hitl ask` exit codes**

| Code | Meaning |
|---:|---|
| `0` | Explicit approval, a typed answer, or a new or existing request ID from `--submit` |
| `1` | Runtime / delivery error, or an approved file is missing or changed |
| `2` | Bad usage or configuration |
| `3` | Any button choice except `approve` |
| `4` | Request expired or local wait ended |
| `5` | Cancelled |

**For CI, use a button approval.** With `--submit`, exit 0 only returns a request ID. Require `hitl wait` to succeed before acting. A short wait can exit 4 while the request remains open.

### If delivery is uncertain

If Telegram or Slack receives a prompt but its response is lost, sending again can create two visible prompts. hitlgate stops sending after an ambiguous failure. The CLI exits 1 and prints the request ID and a `hitl get` command to stderr. Check the saved state and the job before starting another request.

Python callers can catch `DeliveryUncertain`, a subclass of `ChannelError`. For a prompt, `exc.request_id` identifies the original request. An open request is cancelled with reason `delivery_uncertain`. A decision already recorded by another process is preserved. A stale message can remain visible. See [delivery recovery](docs/OPERATIONS.md#recover-from-uncertain-delivery).

---

## Decisions and custom controls

`Decision` is a dataclass:

| Field | Meaning |
|---|---|
| `request_id` | The request this answers; use it with `record_outcome` or `get` |
| `status` | `resolved`, `expired`, `cancelled` or `open` after a local wait ends |
| `option` / `label` | Selected button and its text. Both are `None` on expiry. |
| `actor_id` / `actor_name` | Who pressed it, from Telegram or Slack |
| `at` | Epoch seconds |
| `reason` | `timeout`, `cancelled`, … |
| `value` | Text answer or structured option value |
| `approved` | `True` only if resolved to the explicit `approve` ID |

A button is an `Option`:

- **`popup`** is shown after the press. **`alert=True`** shows a modal instead of a toast in Telegram. Slack shows a private notice.
- **`confirm=True`** makes the same person press the same button twice within `HITL_CONFIRM_WINDOW` seconds (default 120). Replaying the first tap cannot confirm the action.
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

Long text is chunked to the channel's limit; link buttons attach to the final chunk. `send_photo` and `send_document` accept a local path, or an `https://` URL in Telegram only. A plain message carries link buttons only: a button that decides something must belong to a request, where it can be signed and bound to one person.

---

## Polling or webhook

This choice is for Telegram. Slack always uses an outgoing Socket Mode connection.

In polling mode, standalone `hitl ask` and `Client()` start polling automatically. For parallel jobs, run [one listener per token](docs/OPERATIONS.md#shared-jobs) and use `ask --submit` followed by `wait`.

For [webhook delivery](docs/SERVERLESS.md), deploy the HTTPS receiver before registration. `hitl serve` refuses to take over an active webhook. Switching modes affects every program using that token.

Both runners call `handle_update()`. SQLite commits the update ID, decision and event together. Telegram feedback happens afterward, so a failed message edit cannot undo a decision.

---

## Channels and stores

The core depends on two protocols, not on a chat app or SQLite:

| Protocol | Methods | Implementations |
|---|---|---|
| `Channel` | `send`, `close`, `send_text`, `run_forever`, `capabilities` | `TelegramChannel`, `SlackChannel`, `FakeChannel` |
| `Store` | `create`, `get`, `decide`, `answer_text`, `claim_update`, `expire_due`, … | `Store` (SQLite), `MemoryStore` |

`Channel.capabilities` carries `max_text_length`, `max_buttons`, `callback_data_limit`, `can_edit_message`, `supports_text_reply` and `max_file_size`, so the gateway can shrink or refuse a prompt before the channel sees it.

Swap storage without touching call sites:

```python
from hitlgate import MemoryStore, open_store

store = open_store("data/hitl.sqlite")   # SQLite
store = open_store(":memory:")           # MemoryStore
```

SQLite commits the update claim, conditional decision and event together. Only one decision can win. Multiple callers can observe it, so the executor must prevent duplicate execution.

---

## How it stays safe

The chat app is trusted for **identity**, never for **authority**.

A press is accepted only if **all** of these hold, in this order:

1. The button's data parses as `hg1:<token>:<index>:<hmac>` and the signature matches. An invalid signature fails before request lookup.
2. A request exists for `sha256(token)`.
3. The request is still `open`; terminal states answer “Already resolved.”
4. The chat matches the destination. Once the message ID is stored, the tap must match it too.
5. If the request is assigned, the sender matches the assignee.
6. The sender is on the selected bot’s approver list.
7. The request has time remaining. An authorized press after the deadline expires the request.
8. For `confirm=True`, the first eligible press only records `(actor, option, time)`; the same person must press again inside the window.

Unauthorized taps leave the request unchanged. Message edits are restricted to the stored prompt location.

Other properties:

- **One-time tokens.** 12 random URL-safe characters, stored only as SHA-256, consumed by a conditional update.
- **Signed buttons.** Each decision button carries a signed callback payload of at most 64 bytes.
- **No truncated approvals.** If the action does not fit the channel's text budget, only the original `deny` button remains, including its confirmation settings. Oversized questions and prompts without a denial option fail before delivery.
- **Masked logs.** Bot tokens and `sha256=<64 hex>` are redacted before a handler sees them; credential-shaped strings are masked in the audit log.
- **Outbound traffic** goes only to the Telegram Bot API (`HITL_API_BASE`, default `https://api.telegram.org`) or to Slack's API, file and Socket Mode servers.
- **Approved files are pinned.** The CLI and decorator compare SHA-256 hashes before proceeding. Keep the files stable until the action finishes.
- **Least privilege in Slack.** The app can post, upload files and open direct messages. It cannot read conversations.
- **Chat binding.** A reply must match the request’s destination. The default is the configured chat or the lowest allowed user ID.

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
- **Typed answers** are trimmed strings of up to 2000 characters. Numbers must be finite and ratings must be integers from 1 to 5. Validate application-specific constraints separately.
- **Confirm needs the same person twice.** The first press of a `confirm=True` option records only `(actor, option, time)`; the second must land inside `HITL_CONFIRM_WINDOW` seconds (default 120).
- **Serverless storage is the weak spot.** A Vercel `/tmp` SQLite file is per-instance and disappears between invocations, and Cloudflare's Python runtime has no `sqlite3`. A shared store is Phase 2; see [docs/SERVERLESS.md](docs/SERVERLESS.md) for what each host can honestly do.
- **A plain message cannot decide.** Buttons on `send_message` are links only; a decidable button must belong to a signed request, where it is bound to one chat and one person.

---

## Run the tests

```bash
python -m pip install -e ".[dev]"
python -m pytest
```

With uv, run `uv run --extra dev python -m pytest` from a checkout. The suite runs offline and covers decisions, retries, multi-bot isolation, webhook routing and CLI exit codes. For an optional live check, run `python examples/manual_e2e.py` with a dedicated Telegram test bot and no other listener.

---

## Configuration

For [named profiles](docs/OPERATIONS.md#registry-and-storage), `--bot NAME` overrides the exported `HITL_BOT`. Set `HITL_HOME` to choose a private registry and state directory. Named profiles ignore project env files.

Without a profile, the CLI checks the environment, then `.env.local`, then `.env`. Python reads the environment unless you explicitly load a file. The following settings apply to this single-bot workflow.

| Variable | Default | Purpose |
|---|---|---|
| `HITL_CHANNEL` | `telegram` | `telegram` or `slack` |
| `TELEGRAM_BOT_TOKEN` | — | Telegram bot token from `@BotFather` |
| `SLACK_BOT_TOKEN` | — | Slack bot token (`xoxb-`) |
| `SLACK_APP_TOKEN` | — | Slack app-level token (`xapp-`) with `connections:write` |
| `HITL_ALLOWED_USERS` | — | Comma-separated approvers: numeric Telegram IDs or Slack member IDs |
| `HITL_CHAT_ID` | lowest sorted approver ID | Where prompts are sent |
| `HITL_DB` | `data/hitl.sqlite` | SQLite state |
| `HITL_AUDIT_LOG` | `data/audit.jsonl` | Masked JSONL audit log |
| `HITL_SECRET` | derived from the bot token | HMAC key for button callback data |
| `HITL_TIMEOUT` | `600` | Default approval timeout, seconds |
| `HITL_CONFIRM_WINDOW` | `120` | Seconds allowed between the two presses of a `confirm=True` option |
| `HITL_WEBHOOK_SECRET` | derived from `HITL_SECRET` | Secret Telegram echoes in `X-Telegram-Bot-Api-Secret-Token` |
| `HITL_PUBLIC_URL` | — | Default `https://` URL for `hitl telegram mode webhook` |
| `HITL_POLL_TIMEOUT` | `25` | Telegram only. `hitl serve` long-poll seconds. `hitl ask` and Python clients request one-second polls by default. Pass `long_poll=True` to `Client` or `AsyncClient` for a persistent listener. |
| `HITL_API_BASE` | `https://api.telegram.org` | Telegram only. Export in the process environment. Project env files cannot set the API destination. |
| `HITL_LOG_LEVEL` | `info` | `debug`, `info`, `warning` |

An empty approver list blocks requests. A blank `HITL_WEBHOOK_SECRET` uses the derived secret.

---

## Project layout

```text
hitlgate/
├── hitlgate/
│   ├── core/            models, state machine, store, tokens, render, audit, handle_update
│   ├── channels/        Channel protocol, FakeChannel, Telegram (polling / webhook), Slack (Socket Mode)
│   ├── stores/          StoreProtocol, SQLite and memory backends
│   ├── serverless/      ASGI, AWS Lambda, Vercel, Cloudflare adapters
│   ├── sdk/             Client and AsyncClient
│   ├── registry.py      named profiles and isolated storage paths
│   ├── gateway.py       create → send → wait → decide
│   └── cli.py           `hitl` command
├── examples/            offline demos and the manual E2E
├── tests/               offline suite, fake channel, recorded Telegram fixtures
├── docs/                channel setup guides, operations and webhook deployment
├── ARCHITECTURE.md      layers, state machine, concurrency, failure behaviour
└── NOTICE.md            borrowed files, commits, licenses
```

---

## Documentation

| Document | Contents |
|---|---|
| [Set up Telegram](docs/TELEGRAM.md) | Step-by-step guide for new users |
| [Set up Slack](docs/SLACK.md) | Step-by-step guide for new users |
| [Operations](docs/OPERATIONS.md) | Setup, multiple bots, shared listeners, CI and recovery |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Layers, state machine, data model, concurrency, failure behaviour |
| [docs/SERVERLESS.md](docs/SERVERLESS.md) | Polling vs webhook, mode switching, store caveats, ASGI/Lambda/Vercel/Cloudflare |
| [NOTICE.md](NOTICE.md) | Borrowed files, exact commits, licenses, design references |
| [notes/research.md](notes/research.md) | Build-vs-borrow research and decisions |

---

## Roadmap

**Available in this checkout**

- Channel-agnostic core with `Channel` and `Store` protocols.
- Telegram and Slack channels; file previews before approval.
- Named profiles, interactive setup, diagnostics and shared polling listeners.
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

Telegram is a trademark of Telegram FZ-LLC. Slack is a trademark of Slack Technologies, LLC. This project is not affiliated with or endorsed by either. It uses their public APIs only.

## Credits

Three small modules are borrowed, not reinvented, and each file carries its origin:

- `hitlgate/core/jcs.py` and `hitlgate/core/sanitize.py` from [stand-sure-org/phlegyas](https://github.com/stand-sure-org/phlegyas) at `de49cb3256905c8e1829d1023db0dda54edac0d6` (MIT).
- `hitlgate/core/logs.py`, adapted from the token-redacting filter in [nexteralabs/tg_gateway](https://github.com/nexteralabs/tg_gateway) at `9d2615a75d9122cf1f4fb826f01c61479ab57a7c` (MIT).

The one-time token, the `Messenger`-style channel protocol and the deny-when-truncated rule follow [marketcalls/openalgo](https://github.com/marketcalls/openalgo) (AGPL-3.0) as a design reference only; no code was copied. [NOTICE.md](NOTICE.md) lists every borrow, commit and license, plus the repos read for research.
