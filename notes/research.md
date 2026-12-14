# Research: Telegram HITL gateways and approval libraries

Verified on **2026-12-13** by shallow-cloning every repo into `repos/` and reading
`git log -1` and the `LICENSE` file. GitHub/PyPI metadata was used only to shortlist.

Borrow window: commits on or after **2026-11-22**, permissive licence (MIT or
Apache-2.0), small self-contained modules (<= 300 lines).

---

## 1. Verdict

**No existing project is a drop-in fit.** Build `hitlgate`, borrowing three small
files from two repos that are inside the window.

The closest thing to what we want is `nexteralabs/tg_gateway` (MIT, Python,
2026-12-11). It is a real, working Telegram prompt gateway. It is still not a fit,
for reasons that are structural rather than cosmetic:

| Requirement | tg_gateway |
|---|---|
| Blocking `--wait` / `ask()` that returns a decision | No. It POSTs an HMAC webhook to a callback URL the caller must host. |
| Works from a script with no HTTP server | No. You need a reachable endpoint. |
| Typed decisions, idempotency, cancel, expiry as first-class state | Partial: `PENDING -> ANSWERED / EXPIRED`, no typed values, no idempotency key. |
| One process, SQLite, no web stack | No. FastAPI + SQLAlchemy + aiogram + tenacity + Postgres option. |
| CLI | Yes (Typer), but prompt-create only. |
| Source-scoped API keys, receipts, audit chain | No. |

Dependencies are the deal-breaker: `aiogram` + FastAPI + SQLAlchemy for what is
fundamentally "send message, wait for a press". We keep `httpx` + stdlib and talk
to the Bot API directly (3 endpoints: `sendMessage`, `getUpdates`,
`answerCallbackQuery`).

`iris-networks/loopgate` is the right *shape* but is Go, 106k lines, and last pushed
2025-07-08 — 17 months dead. Design reference only.

---

## 2. Verified inventory

| Repo | Last commit (verified) | Licence (verified) | Lang | Size | Decision |
|---|---|---|---|---|---|
| `marketcalls/openalgo` | `436d7e1` 2026-12-13 | AGPL-3.0 | Python | 514 MB | **Reference only. Never copy.** |
| `stand-sure-org/phlegyas` | `de49cb3` 2026-12-11 | MIT | Python | 1.7 MB | **Borrow** (jcs, sanitize) |
| `nexteralabs/tg_gateway` | `9d2615a` 2026-12-11 | MIT | Python | 1.6 MB | **Borrow** (log redaction); design reference for the rest |
| `nodenova/leashd` | `28ad655` 2026-11-28 | Apache-2.0 | Python | 4.5 MB | Reference only — see note |
| `renl/proceed-mcp` | `30843c3` 2026-12-12 | MIT | TypeScript | 5.4 MB | API-shape reference only (wrong language) |
| `rugvedtech1/langgraph-external-hitl` | `beef725` 2026-10-04 | MIT | Python | 250 KB | Reference only (outside window) |
| `nishantmodak/call-a-human-mcp` | `4830d83` 2026-09-13 | Apache-2.0 | Python | 192 KB | Reference only (outside window) |
| `bountify-ai/approved` | `b1a9c5b` 2026-10-01 | MIT | Python | 1.3 MB | Reference only (outside window) |
| `antx-code/openfeedback` | `36416f6` 2026-04-17 | MIT | Rust | 109 KB | CLI-shape reference only |
| `iris-networks/loopgate` | 2025-07-08 | MIT | Go | 28 MB | Reference only (dead, wrong language) |
| `samirmhsnv/mcp-approval-gateway` | 2026-11-23 | MIT | TypeScript | 72 KB | Reference only (wrong language) |
| `johnuopini/secret-gate` | 2026-12-10 | MIT | Go | 6.2 MB | Ideas only (wrong language) |
| `nnemirovsky/sluice` | 2026-12-06 | MIT | Go | 2.2 MB | Ideas only (wrong language) |

### Note on leashd's date

The brief said leashd was "about a day outside the window". That is a
miscalculation: the window opens **2026-11-22** and leashd's commit is
**2026-11-28 22:00 UTC**, which is *inside* the window. It is still reference-only,
but for a different and honest reason: its approval logic (`core/safety/approvals.py`
12.8 KB, `core/interactions.py` 18.7 KB, `connectors/telegram.py` 86.9 KB) is welded
to a 171 KB engine and its own event bus. There is no <= 300 line module that
survives being lifted out, and copying a slice of it would mean carrying its
abstractions into this project.

---

## 3. New candidates found this pass

Searched GitHub for repos pushed since 2026-11-22, Python preferred:

- **`nexteralabs/tg_gateway`** (MIT, Python, 2026-12-11) — the strongest new
  candidate; see the table in section 1. Rejected as a dependency, kept as a
  design reference for per-agent channel routing and HMAC callbacks.
- **`samirmhsnv/mcp-approval-gateway`** (MIT, TypeScript, 2026-11-23, 72 KB) —
  "AI agents read freely, every write waits for human approval on Telegram".
  Very close in intent, but TypeScript and MCP-only. Confirms the design:
  allowlist + inline buttons + deny on timeout.
- **`johnuopini/secret-gate`** (MIT, Go, 2026-12-10) — 1Password retrieval gated by
  Telegram approval. Good confirmation that "approve the *exact* action" beats
  "approve the tool".
- **`nnemirovsky/sluice`** (MIT, Go, 2026-12-06) — MCP gateway + SOCKS5 proxy with
  Telegram approvals. Ideas only.
- **`ragleap/ragleap-core`** (MIT, Python, 2026-12-13, 11 MB) — "AI employees that
  ask before they act". An application, not a library; 46 roles and a web UI.
  Rejected as too large to reuse.

Nothing new is a Python library that answers "ask a human on Telegram and block".

---

## 4. What was read, and what it changed

### openalgo (AGPL — read, re-implement, copy nothing)

- `services/agent/channel_approvals.py` — short random token (`token_urlsafe(9)`)
  held in a bounded dict (64 entries), 24 h life, **taken once**, and only for the
  user the request was routed to (`entry[0].user_id != user_id -> None`). Expired
  entries pruned on every `hold()`. This is the token model we implement, in SQLite.
- `services/agent/chat_bridge.py` — `Messenger` protocol (`say`, `working`, `ask`,
  `show`) and `decide()`. Two rules we adopt:
  - *"Approve approves every call `text` names, so no part of it is cut"* — an
    approval is only offered when the whole action was shown.
  - `TOO_LONG` / `READ_CODE` messages: too long to render means **Deny only**.
- `services/telegram_alert_service.py`, `telegram_bot_service.py` — sync `httpx`
  send with Markdown fallback, polling-only default, `/link` pairing, 30 cmd/min
  rate limit. We take the transport shape, not the code.

### phlegyas (MIT, in window — borrow)

- `phlegyas/jcs.py` (153 lines) — RFC 8785 canonical JSON. Used for the action
  fingerprint so the same request hashed on two machines matches.
- `phlegyas/sanitize.py` (43 lines) — credential masking before anything reaches
  the audit log or Telegram.
- `phlegyas/audit_log.py` (129 lines) — never raises, O_APPEND single write,
  0600, per-field clipping, `O_NOFOLLOW`. Design adopted, code not copied because
  it hardcodes `~/Library/Logs/phlegyas` and its own record schema.
- `.specify/features/approval-notifications/DESIGN.md` §7.3 — the Telegram rules
  worth stealing:
  - `getUpdates` long-poll, **no inbound port**, persist the offset.
  - Accept a callback **only** if `from.id` is the enrolled user, the chat and
    message match, the nonce matches, and it arrives before the deadline.
  - Full operation may ride in Telegram only if it renders losslessly within
    4096 characters; otherwise "Deny only".
  - Telegram is trusted for *identity*, not for authority.

### tg_gateway (MIT, in window — borrow one file)

- `src/tg_gateway/core/security.py` (62 lines) — `TokenRedactingFilter`: strips bot
  tokens (`\d{8,10}:[A-Za-z0-9_-]{30,}`) and `sha256=<64 hex>` from log records
  and exception text. Self-contained, no imports from the package. Borrowed.
- `core/util.py` — showed the shape of HMAC `sha256=<hex>` webhook signing for
  Phase 2.
- Prompt lifecycle `PENDING -> ANSWERED | EXPIRED` and the "answer via button or
  text reply" split informed our state machine (we add `CANCELLED`).

### approved / langgraph-external-hitl / proceed-mcp (reference)

- `approved` — hash-chained append-only log (`prev` link, verified from genesis).
  We implement the same idea over an `events` table (cheap, no extra dependency).
- `langgraph-external-hitl` — records `approver_user_id` at press time and only
  resumes the graph if it matches. Confirms: authorise the *person*, not the button.
- `proceed-mcp` — tool naming we mirror in Phase 3:
  `prepare_approval`, `request_approval`, `get_approval`, `cancel_approval`,
  `acknowledge_approval`.

---

## 5. Borrow ledger (what enters the codebase)

| File in `hitlgate` | Source | Commit | Licence | Lines |
|---|---|---|---|---|
| `core/jcs.py` | `stand-sure-org/phlegyas` `phlegyas/jcs.py` | `de49cb3` | MIT | 153 |
| `core/sanitize.py` | `stand-sure-org/phlegyas` `phlegyas/sanitize.py` | `de49cb3` | MIT | 43 |
| `core/logs.py` | `nexteralabs/tg_gateway` `src/tg_gateway/core/security.py` | `9d2615a` | MIT | ~50 of 62 |

Each carries a header comment with source, commit, licence. `NOTICE.md` at the repo
root mirrors this table. Everything else is written for this project.

---

## 6. Recommendation

Build `hitlgate` around a transport-agnostic core:

1. **Core** owns state: `open -> resolved | expired | cancelled`, versioned,
   fingerprinted, with a hash-chained event log. Server state is the source of
   truth, so a duplicate or late Telegram delivery cannot change anything.
2. **Transport** is a 4-method protocol (`send`, `close`, `run_forever`, and the
   `on_press` callback into the core). Telegram is the first adapter; a CLI/console
   adapter and a fake adapter ship with it.
3. **Three doors**: `import hitlgate`, the `hitl` CLI, and (Phase 2) the REST API.
4. **Deny by default**: timeout, unknown token, wrong user, stale press, oversized
   prompt all resolve to no.

Rationale: every candidate either forces a web stack, a wrong language, a webhook
the caller must host, or a dead codebase. The centre of gravity here is ~1200 lines
of Python we can read end to end, with the hard parts (canonical JSON, masking)
borrowed from repos that are actively maintained and permissively licensed.
