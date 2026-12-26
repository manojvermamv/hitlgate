# Running hitlgate on one host

New here? Start with the [Telegram](TELEGRAM.md) or [Slack](SLACK.md) setup guide. This page covers running hitlgate for real work.

Use this setup for several scripts on one trusted host. The listener and the jobs share a local SQLite file. Each bot needs its own database and one listener (Telegram polling or Slack Socket Mode) or a Telegram webhook receiver. All jobs must share storage. A different machine's local file cannot see the decision.

## Set up

These steps use one Telegram bot. For Slack, follow the [Slack guide](SLACK.md), then use the same `hitl serve`, `--submit` and `hitl wait` commands with one listener per app.

They use a single bot with no `HITL_BOT` selected. For independent bot identities, skip to [Multiple bots](#multiple-bots).

[Install hitlgate](../README.md#install). Create a dedicated bot with @BotFather and press **Start** in its private chat. Run `hitl setup` or `hitl doctor --setup` from a trusted directory. The wizard hides your token and asks before saving to `.env.local`. Add `.env`, `.env.local` and `data/` to your project’s `.gitignore`. Installing a package does not update your ignore rules.

Use the same working directory and settings in every shell. The CLI reads process variables first, then `.env.local`, then `.env`. Set both paths in the listener and job shells. For a custom Telegram endpoint, export `HITL_API_BASE` directly in the process environment. The built-in env file loader ignores this setting to protect the bot token.

```bash
umask 077
mkdir -p "$HOME/.local/state/hitlgate"
export HITL_DB="$HOME/.local/state/hitlgate/approvals.sqlite"
export HITL_AUDIT_LOG="$HOME/.local/state/hitlgate/audit.jsonl"
```

Start one listener per bot. If a webhook is active, `serve` refuses to take over. Only switch with `hitl telegram mode polling` after confirming the bot belongs to this deployment.

```bash
hitl doctor && hitl serve
```

In a job shell with the same environment, submit a harmless test. The first command returns a request ID. Only the wait command establishes approval for this button-only request.

```bash
id=$(hitl ask 'Run staging smoke test for build 941?' --source smoke --timeout 5m --submit) || exit $?
hitl wait "$id" --timeout 5m || exit $?
printf 'Approved request %s\n' "$id"
```

Use a process supervisor to restart the listener after a reboot. While it is running, avoid standalone blocking `hitl ask` commands and default Python clients on that bot. Use `Client(start=False)` with `try/finally` and `client.stop()` for a Python job. Entering the client as a context manager starts its listener.

## Diagnose setup

Run `hitl doctor` as the service user with the same environment as the job. It never prompts or changes Telegram registration. Exit **0** means checks passed, **1** means a storage or channel check failed, and **2** means a configuration or usage error. Only an approval can authorize work.

| Situation | What to do |
|---|---|
| Missing or incorrect credentials | Run `hitl doctor --setup`. Enter keeps a value. Type `-` to clear an optional value. Change exported variables in the shell or secret manager. |
| Chat unavailable | Press **Start** in the private chat or add the bot to the group. A private recipient must be an approver. A blank chat ID selects the lowest allowed user ID. |
| Shell or CI | Inject secrets through the runner and use `hitl doctor --json`. Stop on a nonzero exit. The report includes `ready`, `mode`, `exit_code` and individual `checks`. |
| Webhook deployment | Run [`hitl doctor --mode webhook`](SERVERLESS.md#1-switch-the-bot) after registration. |
| Local storage only | Run `hitl doctor --mode local` without bot credentials. Only the single-bot workflow accepts `--db` and `--audit-log` before `doctor`. |

**Python** can run `hitlgate.setup()` interactively. It leaves the process environment unchanged. Export the settings or call `load_env_file(Path(".env.local"))` before `hitlgate.doctor()`. With explicit settings, use `report = hitlgate.doctor(settings)` or `report = await asyncio.to_thread(hitlgate.doctor, settings)`. Check `report.ready` before starting the client.

**What a pass means** — Doctor briefly takes a SQLite write lock and rolls back, opens an existing audit file for append without writing, and uses temporary probes for missing files. It cannot verify that processes share storage. Telegram checks use only `getMe`, `getChat` and `getWebhookInfo`. Slack checks verify both tokens, the scopes and Socket Mode, and open the approver's direct message without posting. Use the smoke test above to verify actual delivery and replies. Doctor cannot detect another poller or verify the deployed webhook secret.

## Multiple bots

Named profiles are for Telegram. For several Slack apps, use a separate folder and settings for each.

Use a separate bot for a different identity, approval policy or audit history. If projects share those, one bot and a distinct `--source` per project is simpler.

```bash
hitl bot add prod
hitl bot add staging
hitl bot list
hitl doctor --all
```

Choose polling or webhook when prompted. The wizard shows the identity, chat, storage and delivery checks before asking to save. To keep tokens out of the registry, use `hitl bot add staging --token-env STAGING_BOT_TOKEN` instead of the second command. Supply that variable through your secret manager during setup and in every process that contacts Telegram. Otherwise the wizard requests hidden input and stores the token in plaintext in the private registry. `hitl bot list` reports local configuration offline. Use `hitl doctor --all --json` in CI for per-bot checks, healthy and failed totals, and a combined exit code.

**Selection** — Put `--bot NAME` before the command or export `HITL_BOT`. The flag wins. An unknown name fails. With neither, the original single-bot configuration applies. Named bots ignore project env files and global storage overrides. Explicit `--all` checks or serves the entire registry. It cannot be combined with `--bot`.

### Shared jobs

Start `hitl serve --all` in its own terminal, or `hitl --bot prod serve` for just one polling bot. It skips webhook profiles, reports startup failures and keeps healthy polling profiles running. Restart it to pick up changes or retry failed starts. Use these commands in a second shell on the same host.

```bash
export HITL_BOT=prod
id=$(hitl ask "Deploy build 941?" --source payments --idem deploy-941 --submit) || exit $?
hitl wait "$id" --timeout 5m || exit $?
printf 'Approved %s\n' "$id"
```

Keep the same profile for `get`, `wait`, `cancel`, `pending` and `verify-chain`. A blocking `hitl --bot prod ask "Deploy?"` starts its own listener. Use it only when no other process owns polling. A local lock protects named listeners sharing the same state directory. It cannot detect another host or a legacy client using the same token.

### Python clients

For standalone polling, stop any shared listener for the selected bots first. This example runs two independent requests concurrently.

```python
import asyncio
from hitlgate import AsyncClient, BotRegistry

async def run():
    bots = BotRegistry.load()
    async with AsyncClient(bots.settings("prod")) as prod, AsyncClient(bots.settings("staging")) as staging:
        return await asyncio.gather(prod.ask("Deploy build 941?"), staging.ask("Reset staging?"))

production, staging = asyncio.run(run())
```

For shared jobs, use `Client(bots.settings("prod"), start=False)`, call `submit` and `wait_for`, then `stop()` in a `finally` block. Entering the context manager starts polling. In Python, `setup(bot="prod")` and `doctor(bots.settings("prod"))` use the same checks as the CLI.

### Registry and storage

On Linux, the default registry is `~/.config/hitlgate/bots.toml`. Each bot has its own `~/.local/state/hitlgate/<bot-id>/hitl.sqlite` and `audit.jsonl`. The numeric ID keeps history stable across profile names. The XDG config and state variables are respected. On macOS the root is `~/Library/Application Support/hitlgate`, and on Windows it is `%LOCALAPPDATA%\hitlgate`.

Set `HITL_HOME` to use one absolute private directory for both configuration and state. An existing `bots.json` continues using its previous directory and format. Keep one registry outside your repositories. Use separate OS accounts or deployments for mutually untrusted programs.

For CI provisioning, use a token reference and pin the verified numeric Telegram bot ID. The wizard fills in this ID automatically. This sample shows a single profile.

```toml
[bots.prod]
bot_id = 123456789
token_env = "PROD_BOT_TOKEN"
allowed_users = [987654321]
mode = "polling"
```

Use `hitl --bot prod doctor` to verify the deployment. CLI edits rewrite the registry, so keep comments in a separate deployment template.

### Edit, rotate or remove a bot

Check `hitl --bot prod pending`. Finish or cancel open requests, then stop the listener before `hitl bot edit prod` or `hitl bot remove prod`. Rotation keeps the same bot ID and history but changes the derived signing keys. Old buttons stop working. Restart receivers and re-register webhooks after rotation. Removal retains local state and leaves Telegram registration unchanged. To retire a webhook, remove its registration before deleting the local profile. Register a different bot under a fresh name. See [webhook deployment](SERVERLESS.md#named-webhook-profiles).

## What happened?

Use the same `--bot NAME` or exported `HITL_BOT` as the original request for every command below.

- **Unknown bot or missing request** — Check `hitl bot list`, the service account and `HITL_HOME`. A request ID is only meaningful in its own bot’s store.
- **Polling lock busy** — Another local listener may already own this bot. Use [submit and wait](#shared-jobs) or stop that listener. The OS releases the lock when the process exits.
- **Typed answer still pending** — A fast reply may arrive before the prompt ID is saved. The listener allows retries for up to 30 seconds after question creation. Check `hitl get "$id"` first. If the question is still open, select **Reply** on the original message and send the answer again. In Slack, use the text box in the message. Standalone text cannot resolve a request.
- **No prompt** — Check the CLI error, bot identity and destination. A send error exits 1. A cancellation can leave an old message on the phone. Check the stored status before retrying.
- **No answer yet** — Use `hitl pending` and `hitl get "$id"`. Check the listener logs for polling conflicts, then check that both processes use the same absolute database path.
- **Wait ended** — Exit 4 means the local wait ended or the request expired. Expired requests have no selected option. Check `decision.approved` before executing an action. An open request can still receive a decision. Wait on the same ID or explicitly cancel it with `hitl cancel "$id"`. A local cancellation cannot edit a remote message by itself.
- **Approved, execution unreported** — Check the executor before retrying. The operation might have succeeded, failed or never started. The trusted executor calls `client.record_outcome(id, {"ok": True})` on known success or uses `False` for a known failure. Telegram edits are best effort. The database is authoritative.
- **Duplicate execution risk** — Matching retries can share a decision. Use one executor or deduplicate the operation at its destination. Build the prompt from the exact target and immutable inputs the executor uses. Anyone with direct credentials can act independently of this library.

## Recover from uncertain delivery

If a send times out after transmission, Telegram or Slack may already have displayed it. The bot cannot edit an unconfirmed message without its message ID. Older clients, manual retries and external retry policies can still create duplicate prompts.

1. Stop the job on CLI exit 1 or Python `DeliveryUncertain`. For an approval or question, read the request ID from stderr or `exc.request_id`. Plain messages and media have no approval request ID.
2. Run `hitl get "$id"` against the same database. If the request is cancelled with reason `delivery_uncertain`, ignore any stale buttons or reply instructions. A late tap cannot reopen it. If a decision won the race, check the executor before doing anything else.
3. If you still need approval after confirming cancellation, submit a fresh request with a new operation key. Reusing the original key returns the stored request, including any cancellation. It does not resend. Compare request IDs when similar prompts appear.
4. For a crash or storage error that leaves a request open, check the job and explicitly cancel the old request before replacing it. If the cancellation loses a race, read the decision again.

For messages, photos and documents the client retries connection setup and pool failures, with at most three attempts total. A rate limit (429) can also be retried after the requested delay. Delays above 30 seconds are reported to the caller without an early retry. Read and write failures after a possible send stop immediately. This trades occasional manual recovery for fewer duplicate prompts.

## Upgrade to 0.4.0

- [Slack](SLACK.md) is available as a second channel with `HITL_CHANNEL=slack` and the `hitlgate[slack]` extra. Telegram stays the default and needs no changes. Use a fresh `HITL_DB` for each Slack bot token, including after rotation or when moving from a Slack development build. Keep the old database for history.
- Requests can show files before **Approve**: `files=[...]` in Python, `files_from` on `@require_approval` and `hitl ask --file PATH`. See [Preview files before approving](../README.md#preview-files-before-approving).
- Upload time counts toward the approval timeout. Allow several minutes for large files. The limit is 50 MB each in Telegram and 100 MB in Slack. If the request closes during the upload, no prompt is sent.
- After approval, `hitl ask` and `hitl wait` exit 1 if a file is missing or differs from the preview. Run `hitl wait` where the original file paths are available. In Python, check `files_unchanged(request_id)` before using a file from `ask()` or `submit()`.
- Existing databases gain a `files` column on first use. Custom channels reject files until they set `max_file_size` in their capabilities and deliver `request.files` before the prompt.
- Retries with an idempotency key must use the same file paths and contents. The chat app receives file names and contents unmasked and keeps them after the decision. Delete them there if needed.

## Upgrade to 0.3.3

- For persistent Python listeners, set `long_poll=True` on `Client` or `AsyncClient` to retain the configured polling interval. The default one-second poll improves shutdown latency but increases idle polling. Network retries may still delay shutdown. `hitl serve` keeps long polling.
- Cancelling a decorated async task while it waits withdraws its pending request. A decision already recorded stays final. Cancellation cannot undo work already executed.
- Run `hitl doctor` to check the configured bot against an existing database. Local-only checks require no bot. If previous prompts contained credentials in JSON strings, check Telegram and audit history privately and rotate any exposed secrets.

## Upgrade to 0.3.2

- Stop old listeners first. Open each existing SQLite database with its original bot on first use. Earlier databases have no recorded bot identity. The Telegram channel saves the numeric ID and clears the unverified polling offset once. Requests and deduplication records stay intact. Use a separate database for a different bot. Rotating the same bot’s token preserves its offset.
- If a previous prompt or context included AWS credentials, review Telegram history and audit files privately and rotate any exposed credentials. Masking is best effort. Keep secrets out of requests.
- After `stop()` or context exit, create a fresh `Client` or `AsyncClient` before sending or polling again. For async functions, `@require_approval` runs the blocking gateway wait in a worker thread.
- Blank database and audit settings use their default paths. A polling cursor read failure now surfaces during startup. Check the database path, locks and permissions before restarting.

## Upgrade from 0.2.0 to 0.3.0

The `api` extra now installs only Uvicorn. Declare FastAPI or cryptography directly if your own code uses them. The unused `receipts` extra has been removed.

1. Drain or cancel existing prompts, stop writers and back up the database with SQLite's backup facility. Upgrade listener and callers together. The SQLite store adds `confirm_option` on open. Historical audit events remain verifiable with their original, narrower coverage.
2. Use the literal option ID `approve` for authorization. Other choices return CLI exit 3 and remain available as data. A typed answer still exits 0 for question workflows. Never use a typed question, submission, or status lookup as a deployment gate.
3. Use a fresh operation key for new work. Older fingerprints lack the fields required for safe matching and will conflict. Check the old job before assigning a new key. Changing the operation with an existing key raises a conflict. Keep source names and button labels within 64 characters. Choose distinct labels, even after trimming spaces and ignoring case. A shorter retry timeout only limits that caller's wait.
4. Decorated functions expose their function name and explicitly formatted prompt fields. Supply safe extra fields through `context_from`. Missing format fields raise before delivery. Ratings are whole numbers 1 through 5. Numbers must be finite. Valid replies remain strings.
5. Custom stores must support `processing_update(update_id)` as a context manager that commits the claim with the decision and `begin_confirm(..., option_id)`. See the SQLite implementation for the durable contract.

Keep the state directory private. Everyone in the chat can read message contents regardless of approval rights. Masking is best effort. SQLite and JSON exports may contain raw context, replies and outcomes. Keep secrets out of prompts, labels, URLs and logs.

## Developer walkthrough

Use a test bot, test data and a simulated job. Have a developer identify the target in two similar prompts, deny one and approve the other. End a short local wait first, then resume by ID. Record a failed test outcome. Ask what ran, whether a retry is safe and where to check. Record any hesitation or incorrect answer before rollout. The automated equivalent in `tests/test_operator.py` checks the software only.

## Prepare a PyPI release

Use a clean checkout of the intended release commit and an empty `dist/`. Set the version in `hitlgate/__init__.py` before building. The wheel, source archive and CLI all use that value. The package description lives in `docs/PYPI.md`.

Run from the repository root with Python 3.11+ and uv installed.

```sh
uv run --extra dev python -m pytest
uv build
uvx twine check --strict dist/*
python scripts/check_dist.py
uv publish --dry-run
```

The install check needs pip, venv, uv and access to the dependency index. It installs each artifact into fresh environments and checks CLI startup, version, setup help and local storage without contacting Telegram. To build with pip tooling instead, install `build` in a virtual environment and use `python -m build` in place of `uv build`.

The **Quality** workflow runs the test suite on Linux (Python 3.11–3.14), macOS and Windows. It also scans tracked files for secrets and checks both package formats. Run it manually for a dry run. It has no publishing credentials.

To release, publish a GitHub release from the reviewed commit with a tag matching the package version, such as `v0.4.0` for `0.4.0`. The **Release** workflow repeats the checks, verifies the tag against the installed packages and waits for approval in the `pypi` environment. Review the commit and artifacts before approving. The publishing job uses PyPI Trusted Publishing and uploads those same files. Verify with `uvx --from "hitlgate==VERSION" hitl --version` using the released version.
