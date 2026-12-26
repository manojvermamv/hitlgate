"""The ``hitl`` command line.

Exit codes (stable, for scripts):
    0  explicit approval or typed answer
    3  any other option chosen
    4  expired / timed out
    5  cancelled
    2  usage or configuration error
    1  unexpected failure
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from . import __version__
from .channels.base import ChannelError
from .config import ConfigError, Settings, read_env_file
from .doctor import Check, DoctorReport, doctor
from .setup import configure_bot, setup
from .registry import BotRegistry, exclusive
from .core.logs import install_redaction, redact_text
from .core.models import Kind, Status
from .core.render import execution_status, format_time
from .core.sanitize import sanitize_value
from .core.store import Store
from .gateway import Gateway
from .sdk.client import Client

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_DENIED = 3
EXIT_TIMEOUT = 4
EXIT_CANCELLED = 5

log = logging.getLogger("hitlgate")


def parse_duration(raw: str) -> float:
    """``30m``, ``90s``, ``2h``, ``1d`` or plain seconds."""
    text = raw.strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if text and text[-1] in units:
        return float(text[:-1]) * units[text[-1]]
    return float(text)


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    """Resolve storage paths without parsing the rest of the environment.

    Read-only commands must keep working while ``.env`` still holds placeholders.
    """
    if args.bot is not None:
        return BotRegistry.load().paths(args.bot)
    env = _environment(args)
    return Path(env.get("HITL_DB") or "data/hitl.sqlite"), Path(env.get("HITL_AUDIT_LOG") or "data/audit.jsonl")


def _environment(args):
    env = {**read_env_file(Path(".env")), **read_env_file(Path(".env.local")), **os.environ}
    if args.db:
        env["HITL_DB"] = args.db
    if args.audit_log:
        env["HITL_AUDIT_LOG"] = args.audit_log
    return env


def build_settings(args: argparse.Namespace) -> Settings:
    if args.bot is not None:
        return BotRegistry.load().settings(args.bot)
    return Settings.from_env(_environment(args))


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(levelname)s %(name)s: %(message)s",
    )
    install_redaction(logging.getLogger("hitlgate"), logging.getLogger("httpx"))
    try:
        return _dispatch(args)
    except EOFError:
        print("Cancelled. No changes saved.", file=sys.stderr)
        return EXIT_USAGE
    except ConfigError as exc:
        if args.command == "doctor" and args.json:
            print(json.dumps(DoctorReport(args.mode or "profile", (Check("config", False, str(exc)),), 2).to_dict()))
        else:
            print(f"config: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (ChannelError, OSError, sqlite3.Error) as exc:
        print(f"Operation failed: {redact_text(str(exc))}. Check delivery and local storage.",
              file=sys.stderr)
        return EXIT_ERROR
    except (ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return EXIT_CANCELLED


def _manage(args):
    bots = BotRegistry.load()
    if args.action == "list":
        if bots.names:
            print(f"{'BOT':20} {'MODE':10} CONFIGURATION")
        for name in bots.names:
            mode = bots.profile(name).get("mode", "polling")
            try:
                bots.settings(name)
                status = "configured"
            except ConfigError:
                status = "needs setup"
            label = mode if mode in ("polling", "webhook") else "invalid"
            print(f"{name:20} {label:10} {status}")
        if not bots.names:
            print("No bots registered. Run hitl bot add NAME.")
        return EXIT_OK
    if args.action == "add" and args.name in bots.names:
        raise ConfigError("Name already registered. Use hitl bot edit NAME.")
    if args.action != "add":
        bots.profile(args.name)
    if args.action == "remove":
        db, _ = bots.paths(args.name)
        if db.exists() and Store(db).list_open():
            print("Warning: open requests remain. Stop the listener and resolve them first.")
        if not sys.stdin.isatty() or input("Type the bot name to remove its registration: ") != args.name:
            raise ConfigError("Cancelled. No changes saved.")
        bots.remove(args.name)
        print("Registration removed. State and audit history retained.")
        return EXIT_OK
    report = configure_bot(bots, args.name, args.mode, args.token_env)
    return report.exit_code


def _profile_check(bots, name, mode):
    try:
        return doctor(bots.settings(name, local=mode == "local"), mode=mode)
    except ConfigError as exc:
        return DoctorReport(mode or "profile", (Check("config", False, str(exc)),), EXIT_USAGE)


def _preflight(args: argparse.Namespace) -> int:
    if args.command == "setup" or args.setup:
        if args.db or args.audit_log or getattr(args, "all", False):
            raise ConfigError("Interactive setup configures one bot at a time without path overrides.")
        report = setup(mode=args.mode, bot=args.bot, channel=getattr(args, "channel", None))
        if args.bot is not None:
            return report.exit_code
    elif args.all:
        bots = BotRegistry.load()
        if not bots.names:
            raise ConfigError("No bots registered. Run hitl bot add NAME.")
        reports = {n: _profile_check(bots, n, args.mode) for n in bots.names}
        code = max(r.exit_code for r in reports.values())
        healthy = sum(r.ready for r in reports.values())
        failed = len(reports) - healthy
        if args.json:
            print(json.dumps({"ready": code == 0, "exit_code": code,
                              "healthy": healthy, "failed": failed,
                              "bots": {n: r.to_dict() for n, r in reports.items()}}))
        else:
            for name, result in reports.items():
                print(name)
                _show(result, False, name)
            print(f"{healthy} healthy · {failed} failed")
        return code
    elif args.bot is not None:
        report = _profile_check(BotRegistry.load(), args.bot, args.mode)
    else:
        try:
            report = doctor(mode=args.mode, env=_environment(args))
        except (OSError, UnicodeError):
            raise ConfigError("Check permissions and UTF-8 encoding of .env.local and .env.") from None
    return _show(report, getattr(args, "json", False), args.bot)


def _show(report, as_json, name=None):
    if as_json:
        print(json.dumps(report.to_dict()))
    else:
        for check in report.checks:
            print(f"[{'ok' if check.ok else 'FAIL'}] {check.name}  {check.message}")
        if report.exit_code == EXIT_USAGE and report.mode != "local":
            suffix = " --mode webhook" if report.mode == "webhook" else ""
            print(f"For interactive bot setup, run {_command(name)} doctor --setup{suffix}.")
        print(f"{report.mode} checks {'passed' if report.ready else 'failed'}.")
    return report.exit_code


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "bot":
        if args.bot is not None or args.db or args.audit_log:
            raise ConfigError("Use hitl bot ACTION NAME without global overrides.")
        return _manage(args)
    if getattr(args, "all", False):
        if args.bot is not None:
            raise ConfigError("Select either --bot or --all.")
    elif args.bot is None:
        args.bot = os.environ.get("HITL_BOT")
    if (args.bot is not None or getattr(args, "all", False)) and (args.db or args.audit_log):
        raise ConfigError("Named bots use isolated storage. Remove --db and --audit-log.")
    if args.command in ("doctor", "setup"):
        return _preflight(args)
    if args.command in ("send", "ask"):
        settings = build_settings(args)
        return _send(args, settings) if args.command == "send" else _ask(args, settings)
    if args.command == "telegram":
        settings = build_settings(args)
        if settings.bot_name and args.action == "mode":
            if args.kind != settings.bot_mode:
                raise ConfigError("First set the intended mode with hitl bot edit NAME --mode MODE.")
            if args.secret or (args.url and settings.public_url and args.url != settings.public_url):
                raise ConfigError("Use the registered webhook settings without conflicting overrides.")
            with exclusive(settings.db_path.parent / "polling.lock"):
                return _telegram(args, settings)
        return _telegram(args, settings)
    if args.command == "serve":
        return _serve(args)
    if args.command == "slack":
        from .channels.slack.manifest import create_app_url, manifest
        print(json.dumps(manifest(), indent=2))
        print(f"Create the app: {create_app_url()}", file=sys.stderr)
        return EXIT_OK

    # Everything below is local: no token, no allow-list, no network.
    db, audit = _paths(args)
    if args.command == "get":
        return _get(args, Store(db))
    if args.command == "cancel":
        return _cancel(args, db, audit)
    if args.command == "pending":
        return _pending(args, Store(db))
    if args.command == "wait":
        return _wait_cmd(args, db, audit)
    if args.command == "verify-chain":
        ok = Store(db).verify_chain()
        print("chain ok" if ok else "chain BROKEN")
        return EXIT_OK if ok else EXIT_ERROR
    return EXIT_USAGE


def _chat(raw: str) -> int | str:
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"[CDGUW][A-Z0-9]{5,}", raw):
        return raw
    raise argparse.ArgumentTypeError("use a numeric Telegram chat ID or a Slack ID such as C012AB3CD")


def _check_chat(args: argparse.Namespace, settings: Settings) -> None:
    if args.chat is not None and isinstance(args.chat, str) != (settings.channel == "slack"):
        raise ConfigError(f"--chat does not match the configured channel ({settings.channel}).")


def _send(args: argparse.Namespace, settings: Settings) -> int:
    _check_chat(args, settings)
    client = Client(settings, start=False)
    try:
        client.send_message(args.text, args.chat)
    finally:
        client.stop()
    print("sent")
    return EXIT_OK


def _ask(args: argparse.Namespace, settings: Settings) -> int:
    settings.require_allowlist()
    _check_chat(args, settings)
    input_type = "text" if args.text else args.input
    options = Client.parse_options(args.option) if args.option else None
    timeout = parse_duration(args.timeout) if args.timeout else settings.default_timeout
    client = Client(settings, start=False)
    try:
        if not args.submit and (settings.bot_name or settings.channel == "slack"):
            client.start()  # Slack does not queue offline taps.
        request = client.submit(
            args.prompt, options, kind=Kind.QUESTION if input_type else Kind.APPROVAL,
            timeout=timeout, context=_read_context(args.context), source=args.source,
            idempotency_key=args.idem, chat_id=args.chat, input_type=input_type,
            details_url=args.details_url, files=args.file,
        )
        if args.submit:
            print(request.id)
            return EXIT_OK
        if request.status is Status.OPEN:
            _waiting(request, args.bot)
            client.start()
        decision = client.wait_for(request.id, timeout)
        return _report_checked(client, request.id, decision, args)
    finally:
        client.stop()


def _command(bot):
    return f"hitl --bot {bot}" if bot else "hitl"


def _waiting(request, bot) -> None:
    print(f"Waiting for #{request.id} · expires {format_time(request.expires_at)} · "
          f"check with {_command(bot)} get {request.id}", file=sys.stderr, flush=True)


def _telegram(args: argparse.Namespace, settings: Settings) -> int:
    """Switch the bot between polling and webhook; print what is live."""
    from .channels.telegram import TelegramChannel
    from .core.store import Store

    if getattr(args, "secret", None):
        settings = replace(settings, webhook_secret=args.secret)
    settings.require_telegram()
    channel = TelegramChannel(settings, Store(settings.db_path))
    drop = bool(getattr(args, "drop_pending", False))

    try:
        if args.action == "info":
            print(json.dumps(channel.api.get_me(), indent=2, sort_keys=True))
            return EXIT_OK

        if args.kind == "polling":
            channel.use_polling(drop_pending=drop)
            print("telegram mode: polling (webhook removed)")
            print(f"Start the listener with {_command(settings.bot_name)} serve")
            return EXIT_OK

        url = args.url or settings.public_url
        channel.use_webhook(url, drop_pending=drop)
        print("telegram mode: webhook registered")
        print("serve the endpoint with: uvicorn hitlgate.serverless.asgi:app")
        return EXIT_OK
    finally:
        channel.close_api()


def _wait_for_stop():
    stop = threading.Event()
    previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        stop.wait()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)


def _serve(args: argparse.Namespace) -> int:
    if args.drop_pending and (args.all or args.bot is not None):
        raise ConfigError("Discarding updates requires an explicit telegram mode command per bot.")
    bots = BotRegistry.load() if args.all else None
    names = bots.names if bots else [args.bot]
    clients = []
    failed = False
    try:
        for name in names:
            if bots and bots.profile(name).get("mode") == "webhook":
                print(f"{name}: webhook profile, skipping polling.")
                continue
            try:
                settings = bots.settings(name) if bots else build_settings(args)
                settings.require_allowlist()
                client = Client(settings, start=False, long_poll=True)
                try:
                    if not settings.bot_name:
                        client.transport.check_polling()
                        if args.drop_pending:
                            client.transport.use_polling(drop_pending=True)
                    client.start()
                except BaseException:
                    client.stop()
                    raise
                clients.append(client)
                verb = "listening on Slack" if settings.channel == "slack" else "polling"
                print(f"{name or 'default'}: {verb} for answers. Ctrl+C to stop.", flush=True)
            except (ConfigError, ChannelError, OSError, sqlite3.Error) as exc:
                if not args.all:
                    raise
                failed = True
                print(f"{name}: failed to start ({type(exc).__name__}). Run hitl --bot {name} doctor.",
                      file=sys.stderr)
        if not clients:
            raise ConfigError("No polling bots started. Check hitl doctor --all.")
        _wait_for_stop()
    finally:
        for client in clients:
            client.request_stop()
        for client in clients:
            client.stop()
    return EXIT_ERROR if failed else EXIT_OK


def _report_checked(source, request_id: str, decision, args: argparse.Namespace) -> int:
    """Never report success for a file that differs from the one the approver saw."""
    if decision.approved and not source.files_unchanged(request_id):
        print("An approved file is missing or has changed. Do not use it; ask again.", file=sys.stderr)
        return EXIT_ERROR
    return _report(decision, args)


def _report(decision, args: argparse.Namespace) -> int:
    if decision.status is Status.OPEN:
        print(f"Wait ended. Request still open. Check with {_command(args.bot)} get {decision.request_id}",
              file=sys.stderr)
    payload = decision.to_dict()
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        who = decision.actor_name or decision.actor_id
        if decision.option is None and decision.value is not None:
            shown = str(decision.value)
            shown = shown if len(shown) <= 200 else shown[:197] + "…"
            print(f"{decision.status.value}: {shown}" + (f" by {who}" if who else ""))
        else:
            print(f"{decision.status.value}: {decision.option or '-'} ({decision.label or '-'})"
                  + (f" by {who}" if who else "")
                  + (f" [{decision.reason}]" if decision.reason else ""))
    if decision.status in (Status.OPEN, Status.EXPIRED):
        return EXIT_TIMEOUT
    if decision.status is Status.CANCELLED:
        return EXIT_CANCELLED
    if decision.status is Status.RESOLVED and decision.option is None and decision.value is not None:
        return EXIT_OK  # a typed answer
    if decision.status is Status.RESOLVED and decision.approved:
        return EXIT_OK
    return EXIT_DENIED


def _get(args: argparse.Namespace, store: Store) -> int:
    request = store.get(args.request_id)
    if request is None:
        print(f"no such request: {args.request_id}", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps(request.public(), indent=2, sort_keys=True, default=str))
    else:
        print(f"{request.id}  {request.status.value}  {request.kind.value}  {request.source}")
        print(f"prompt: {sanitize_value(request.prompt)}")
        for file in request.files:
            print(f"file: {sanitize_value(file.label)}")
        if request.status is Status.OPEN:
            print(f"expires {format_time(request.expires_at)}")
        if request.decision:
            print(f"decision: {sanitize_value(request.decision.to_dict())}")
            if request.decision.approved:
                print(execution_status(request))
        if request.outcome is not None:
            print(f"outcome: {sanitize_value(request.outcome)}")
    return EXIT_OK


def _wait_cmd(args: argparse.Namespace, db: Path, audit: Path) -> int:
    local = Settings(db_path=db, audit_path=audit)
    gateway = Gateway(local, Store(db))
    timeout = parse_duration(args.timeout) if args.timeout else None
    request = gateway.get(args.request_id)
    if request and request.status is Status.OPEN:
        _waiting(request, args.bot)
    decision = gateway.wait_for(args.request_id, timeout)
    return _report_checked(gateway, args.request_id, decision, args)


def _cancel(args: argparse.Namespace, db: Path, audit: Path) -> int:
    local = Settings(db_path=db, audit_path=audit)
    gateway = Gateway(local, Store(db))
    closed = gateway.cancel(args.request_id)
    if closed is None:
        print(f"nothing open with id {args.request_id}", file=sys.stderr)
        return EXIT_USAGE
    print(f"cancelled {closed.id}")
    return EXIT_OK


def _pending(args: argparse.Namespace, store: Store) -> int:
    rows = store.list_open(args.source)
    if args.json:
        print(json.dumps([r.public() for r in rows], indent=2, sort_keys=True, default=str))
        return EXIT_OK
    for request in rows:
        print(f"{request.id}  {sanitize_value(request.source):12}  {request.kind.value:9}  "
              f"{sanitize_value(request.prompt)[:60]}  expires {format_time(request.expires_at)}")
    print(f"{len(rows)} open")
    return EXIT_OK


def _read_context(path: str | None) -> dict:
    if not path:
        return {}
    raw = Path(path).read_text(encoding="utf-8")
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"data": parsed}
    except ValueError:
        return {"text": raw}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hitl", description="Ask a human, from anything.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--bot", help="registered bot name (default: HITL_BOT)")
    parser.add_argument("--db", help="SQLite path (default: HITL_DB)")
    parser.add_argument("--audit-log", help="JSONL path (default: HITL_AUDIT_LOG)")
    parser.add_argument("--log-level", default="warning")
    sub = parser.add_subparsers(dest="command", required=True)

    bot = sub.add_parser("bot", help="manage named bots")
    actions = bot.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    for action in ("add", "edit", "remove"):
        command = actions.add_parser(action)
        command.add_argument("name")
        if action != "remove":
            command.add_argument("--mode", choices=["polling", "webhook"])
            command.add_argument("--token-env", help="environment variable holding the bot token")

    check = sub.add_parser("doctor", help="check local storage and Telegram or Slack setup")
    check.add_argument("--all", action="store_true", help="check all registered bots")
    check.add_argument("--mode", choices=["polling", "webhook", "local"])
    output = check.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="noninteractive CI report")
    output.add_argument("--setup", action="store_true", help="run interactive setup first")
    wizard = sub.add_parser("setup", help="configure the selected bot interactively and run doctor")
    wizard.add_argument("--mode", choices=["polling", "webhook"])
    wizard.add_argument("--channel", choices=["telegram", "slack"])

    send = sub.add_parser("send", help="send a plain message")
    send.add_argument("text")
    send.add_argument("--chat", type=_chat, help="Telegram chat ID or Slack channel or member ID")

    ask = sub.add_parser("ask", help="ask and wait for a decision")
    ask.add_argument("prompt")
    ask.add_argument("--option", action="append", metavar="id=Label",
                     help="repeatable; only id=approve authorizes")
    ask.add_argument("--timeout", help="30m, 90s, 2h, or seconds")
    ask.add_argument("--context", help="path to a JSON or text block shown with the prompt")
    ask.add_argument("--source", default="cli")
    ask.add_argument("--idem", help="idempotency key: a retry reuses the first request")
    ask.add_argument("--chat", type=_chat, help="Telegram chat ID or Slack channel or member ID")
    ask.add_argument("--text", action="store_true", help="ask for a typed reply")
    ask.add_argument("--input", choices=["text", "number", "rating"],
                     help="free-form input; the human replies to the message")
    ask.add_argument("--details-url", help="link shown with the prompt")
    ask.add_argument("--file", action="append", metavar="PATH",
                     help="repeatable; show a file before the prompt")
    ask.add_argument("--submit", action="store_true",
                     help="deliver without waiting; print the request id")
    ask.add_argument("--json", action="store_true")

    wait = sub.add_parser("wait", help="block until a submitted request is decided")
    wait.add_argument("request_id")
    wait.add_argument("--timeout", help="give up after 30m, 90s, 2h, or seconds")
    wait.add_argument("--json", action="store_true")

    get = sub.add_parser("get", help="show one request")
    get.add_argument("request_id")
    get.add_argument("--json", action="store_true")

    cancel = sub.add_parser("cancel", help="cancel an open request")
    cancel.add_argument("request_id")

    pending = sub.add_parser("pending", help="list open requests")
    pending.add_argument("--source")
    pending.add_argument("--json", action="store_true")

    sub.add_parser("verify-chain", help="verify the event hash chain")

    serve = sub.add_parser("serve", help="run the Telegram or Slack listener here")
    serve.add_argument("--all", action="store_true", help="run all registered polling profiles")
    serve.add_argument("--drop-pending", action="store_true",
                       help="discard updates queued while the bot was offline")

    slack = sub.add_parser("slack", help="print the Slack app manifest")
    slack.add_argument("action", choices=["manifest"])

    telegram = sub.add_parser("telegram", help="inspect or switch the bot's mode")
    tg_sub = telegram.add_subparsers(dest="action", required=True)
    mode = tg_sub.add_parser("mode", help="switch between polling and webhook")
    mode.add_argument("kind", choices=["polling", "webhook"])
    mode.add_argument("--url", help="https URL Telegram should call")
    mode.add_argument("--secret", help="secret_token (default: derived from HITL_SECRET)")
    mode.add_argument("--drop-pending", action="store_true")
    tg_sub.add_parser("info", help="show the bot identity from getMe")
    return parser


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
