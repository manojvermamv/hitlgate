# One host, one listener

Use this setup for several scripts on one trusted host. The listener and the jobs share a local SQLite file. Each bot needs its own database and one polling listener. A webhook still requires shared storage. A different machine's local file cannot see the decision.

## Set up

Install the package as described in the README. Use a dedicated bot and a private chat. Start a conversation with the bot before sending a prompt. In each shell, run from the same project directory and load the same settings. The CLI reads the process environment first, then `.env.local`, then `.env`. Put credentials only in the environment or the ignored local file. For Python, export the variables or explicitly call `load_env_file(Path(".env.local"))` before constructing a client.

```bash
umask 077
mkdir -p "$HOME/.local/state/hitlgate"
export HITL_DB="$HOME/.local/state/hitlgate/approvals.sqlite"
export HITL_AUDIT_LOG="$HOME/.local/state/hitlgate/audit.jsonl"
```

In the listener shell, run the following commands. Starting `serve` removes any webhook registered for this bot. Avoid using a bot that another service relies on.

```bash
hitl telegram info
hitl serve
```

In a job shell with the same environment, submit a harmless test. The first command returns a request ID. Only the wait command establishes approval for this button-only request.

```bash
id=$(hitl ask 'Run staging smoke test for build 941?' --source smoke --timeout 5m --submit) || exit $?
hitl wait "$id" --timeout 5m || exit $?
printf 'Approved request %s\n' "$id"
```

Use a process supervisor to restart the listener after a reboot. While it is running, avoid standalone blocking `hitl ask` commands and default Python clients on that bot. Use `Client(start=False)` with `try/finally` and `client.stop()` for a Python job. Entering the client as a context manager starts polling.

## What happened?

- **Typed answer still pending** — Check that Telegram shows the original question above the input box. If the ForceReply prompt disappeared or the question has buttons, select **Reply** on the question and send the answer again. A standalone message cannot resolve a request. In groups the prompt can appear for other members too, but only an authorized sender can answer.
- **No prompt** — Check the CLI error, bot identity and destination. A send error exits 1. A cancellation can leave an old message on the phone. Check the stored status before retrying.
- **No answer yet** — Use `hitl pending` and `hitl get "$id"`. Check the listener logs for polling conflicts, then check that both processes use the same absolute database path.
- **Wait ended** — Exit 4 means the local wait ended or the request expired. An open request can still receive a decision. Wait on the same ID or explicitly cancel it with `hitl cancel "$id"`. A local cancellation cannot edit a remote message by itself.
- **Approved, execution unreported** — Check the executor before retrying. The operation might have succeeded, failed or never started. The trusted executor calls `client.record_outcome(id, {"ok": True})` on known success or uses `False` for a known failure. Telegram edits are best effort. The database is authoritative.
- **Duplicate execution risk** — Matching retries can share a decision. Use one executor or deduplicate the operation at its destination. Build the prompt from the exact target and immutable inputs the executor uses. Anyone with direct credentials can act independently of this library.

## Recover from uncertain delivery

If a send times out after transmission, Telegram may already have displayed it. The bot cannot edit an unconfirmed message without its message ID. Older clients, manual retries and external retry policies can still create duplicate prompts.

1. Stop the job on CLI exit 1 or Python `DeliveryUncertain`. For an approval or question, read the request ID from stderr or `exc.request_id`. Plain messages and media have no approval request ID.
2. Run `hitl get "$id"` against the same database. If the request is cancelled with reason `delivery_uncertain`, ignore any stale buttons or reply instructions. A late tap cannot reopen it. If a decision won the race, check the executor before doing anything else.
3. If you still need approval after confirming cancellation, submit a fresh request with a new operation key. Reusing the original key returns the stored request, including any cancellation. It does not resend. Compare request IDs when similar prompts appear.
4. For a crash or storage error that leaves a request open, check the job and explicitly cancel the old request before replacing it. If the cancellation loses a race, read the decision again.

For messages, photos and documents the client retries connection setup and pool failures, with at most three attempts total. A Telegram 429 can also be retried after the requested delay. Delays above 30 seconds are reported to the caller without an early retry. Read and write failures after a possible send stop immediately. This trades occasional manual recovery for fewer duplicate prompts.

## Upgrade from 0.2.0

1. Drain or cancel existing prompts, stop writers and back up the database with SQLite's backup facility. Upgrade listener and callers together. The SQLite store adds `confirm_option` on open. Historical audit events remain verifiable with their original, narrower coverage.
2. Use the literal option ID `approve` for authorization. Other choices return CLI exit 3 and remain available as data. A typed answer still exits 0 for question workflows. Never use a typed question, submission, or status lookup as a deployment gate.
3. Use a fresh operation key for new work. Older fingerprints lack the fields required for safe matching and will conflict. Check the old job before assigning a new key. Changing the operation with an existing key raises a conflict. Keep source names and button labels within 64 characters. Choose distinct labels, even after trimming spaces and ignoring case. A shorter retry timeout only limits that caller's wait.
4. Decorated functions expose their function name and explicitly formatted prompt fields. Supply safe extra fields through `context_from`. Missing format fields raise before delivery. Ratings are whole numbers 1 through 5. Numbers must be finite. Valid replies remain strings.
5. Custom stores must support `processing_update(update_id)` as a context manager that commits the claim with the decision and `begin_confirm(..., option_id)`. See the SQLite implementation for the durable contract.

Keep the state directory private. Telegram recipients can read message contents regardless of approval rights. Masking is best effort. SQLite and JSON exports may contain raw context, replies and outcomes. Keep secrets out of prompts, labels, URLs and logs.

## Developer walkthrough

Use a test bot, test data and a simulated job. Have a developer identify the target in two similar prompts, deny one and approve the other. End a short local wait first, then resume by ID. Record a failed test outcome. Ask what ran, whether a retry is safe and where to check. Record any hesitation or incorrect answer before rollout. The automated equivalent in `tests/test_operator.py` checks the software only.
