"""Preflight for the built-in SQLite and Telegram deployment."""

from __future__ import annotations

import math
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from .channels.base import ChannelError
from .channels.telegram import BotApi
from .config import BOT_TOKEN_RE, ConfigError, Settings


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    message: str


@dataclass(frozen=True)
class DoctorReport:
    mode: str
    checks: tuple[Check, ...]
    exit_code: int

    @property
    def ready(self) -> bool:
        return self.exit_code == 0

    def to_dict(self) -> dict:
        return {**asdict(self), "ready": self.ready}


def _storage(path: Path, sqlite: bool, bot_id: str = "") -> Check:
    name = "sqlite" if sqlite else "audit"
    key = "HITL_DB" if sqlite else "HITL_AUDIT_LOG"
    try:
        # A fresh install need not have a data directory yet.
        parent = path.parent
        while not parent.exists():
            if parent == parent.parent or parent.is_symlink():
                raise OSError
            parent = parent.parent
        if path.exists() or path.is_symlink():
            if not path.is_file():
                raise OSError
            if sqlite:
                uri = path.absolute().as_uri() + "?mode=rw"
                with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("SELECT count(*) FROM sqlite_master").fetchone()
                    bound = bot_id and db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
                    ).fetchone()
                    owner = bound and db.execute(
                        "SELECT value FROM meta WHERE key = 'telegram_bot_id'").fetchone()
                    db.rollback()
                if owner and owner[0] != bot_id:
                    return Check(name, False, "Database belongs to a different bot. "
                                 "Use a separate HITL_DB or a named profile.")
            else:
                os.close(os.open(path, os.O_WRONLY | os.O_APPEND))
        else:
            with tempfile.TemporaryDirectory(dir=parent) as tmp:
                probe = Path(tmp) / "probe"
                if sqlite:
                    with closing(sqlite3.connect(probe)) as db:
                        db.execute("CREATE TABLE probe (id INTEGER)")
                else:
                    probe.write_bytes(b"test")
    except (OSError, sqlite3.Error, ValueError):
        return Check(name, False, f"Check {key} file type, permissions, free space and locks.")
    return Check(name, True, f"{key} passed the write probe.")


def _telegram(settings: Settings, mode: str) -> list[Check]:
    checks = []
    command = f"hitl --bot {settings.bot_name}" if settings.bot_name else "hitl"
    try:
        with BotApi(settings) as api:
            def query(method, payload=None):
                try:
                    result = api.call(method, payload, timeout=5)
                    return result if isinstance(result, dict) else {}
                except (ChannelError, httpx.InvalidURL, ValueError):
                    return {}

            bot = query("getMe")
            if settings.bot_name and bot and str(bot.get("id")) != settings.bot_token.partition(":")[0]:
                return [Check("identity", False, "Telegram identity mismatch. Check the registered token.")]
            if bot.get("is_bot") is not True:
                return [Check("bot", False, "getMe failed. Check connectivity, HITL_API_BASE, "
                              "rate limits and the token from @BotFather.")]
            checks.append(Check("bot", True, "Telegram accepted the bot token."))
            if settings.bot_name:
                checks.append(Check("identity", True, f"Verified the Telegram identity for {settings.bot_name}."))
            chat_id = settings.default_chat
            if chat_id:
                chat = query("getChat", {"chat_id": chat_id})
                kind = chat.get("type")
                if chat.get("id") != chat_id or kind not in ("private", "group", "supergroup"):
                    checks.append(Check("chat", False, "Press Start in the bot chat or add the bot "
                                        "to the group. Verify HITL_CHAT_ID and bot permissions."))
                elif kind == "private" and chat_id not in settings.allowed_users:
                    checks.append(Check("chat", False, "Private recipient must be an approver. "
                                        "Check HITL_CHAT_ID and HITL_ALLOWED_USERS."))
                else:
                    checks.append(Check("chat", True, f"Telegram found the {kind} chat."))
            info = query("getWebhookInfo")
            url = info.get("url")
            if not isinstance(url, str):
                checks.append(Check("updates", False, "Cannot read getWebhookInfo. Check Telegram access."))
            elif mode == "polling" and url:
                checks.append(Check("updates", False, "Webhook active. Check bot ownership before "
                                    f"switching with {command} telegram mode polling."))
            elif mode == "webhook" and (not url.startswith("https://") or
                                        (settings.public_url and url != settings.public_url)):
                checks.append(Check("updates", False, "Verify HITL_PUBLIC_URL and register the "
                                    f"intended endpoint with {command} telegram mode webhook."))
            elif mode == "webhook" and info.get("allowed_updates") and not all(
                event in info["allowed_updates"] for event in ("message", "callback_query")
            ):
                checks.append(Check("updates", False, "Re-register the webhook for message and callback_query."))
            else:
                checks.append(Check("updates", True, f"Telegram registration matches {mode} mode."))
    except (ValueError, OSError, httpx.InvalidURL):
        checks.append(Check("bot", False, "Check HITL_API_BASE, proxy and TLS settings."))
    return checks


def _slack(settings: Settings) -> list[Check]:
    from .channels.slack import SlackApi
    from .channels.slack.manifest import BOT_SCOPES

    checks = []
    api = SlackApi(settings)
    try:
        try:
            identity = api.call("auth.test")
        except ChannelError as exc:
            return [Check("bot", False, str(exc))]
        checks.append(Check("bot", True, "Slack accepted the bot token."))
        missing = sorted(set(BOT_SCOPES) - set(identity["_scopes"].replace(" ", "").split(",")))
        checks.append(Check("scopes", not missing, "Bot scopes are complete." if not missing else
                            f"Missing bot scopes: {', '.join(missing)}. Update and reinstall the app."))
        try:
            import websockets.sync.client  # noqa: F401
            api.open_socket_url()
            checks.append(Check("updates", True, "Socket Mode is ready."))
        except ImportError:
            checks.append(Check("updates", False, 'Install "hitlgate[slack]".'))
        except ChannelError as exc:
            checks.append(Check("updates", False, str(exc)))
        target = str(settings.default_chat)
        if target[:1] in "UW":
            try:
                api.open_dm(target)
                checks.append(Check("chat", True, "The app can open the approver's DM."))
            except ChannelError as exc:
                checks.append(Check("chat", False, str(exc)))
        else:
            checks.append(Check("chat", True, "HITL_CHAT_ID is a channel. Invite the app there with /invite."))
    finally:
        api.close()
    return checks


def doctor(settings: Settings | None = None, *, mode: str | None = None,
           env: dict[str, str] | None = None) -> DoctorReport:
    """Check before starting a client. No sends, polling or webhook changes."""
    if settings is None and env is None and "HITL_BOT" in os.environ:
        try:
            from .registry import BotRegistry
            settings = BotRegistry.load().settings(os.environ["HITL_BOT"], local=mode == "local")
        except ConfigError as exc:
            return DoctorReport(mode or "profile", (Check("config", False, str(exc)),), 2)
    mode = mode or (settings and settings.bot_mode) or "polling"
    if mode not in ("polling", "webhook", "local"):
        raise ValueError("Choose polling, webhook or local.")
    if settings and settings.bot_mode and mode not in ("local", settings.bot_mode):
        error = Check("mode", False, f"{settings.bot_name} uses {settings.bot_mode}. "
                      f"Run hitl --bot {settings.bot_name} doctor to check its configured mode.")
        return DoctorReport(mode, (error,), 2)
    checks = []
    if settings is None:
        values = dict(os.environ if env is None else env)
        if mode == "local":
            values = {k: v for k, v in values.items() if k in ("HITL_DB", "HITL_AUDIT_LOG")}
        try:
            settings = Settings.from_env(values)
        except ConfigError as exc:
            chosen = values.get("HITL_CHANNEL", "").strip().lower()
            token_key = "SLACK_BOT_TOKEN" if chosen == "slack" else "TELEGRAM_BOT_TOKEN"
            checks.append(Check("config", False, f"{exc} Run hitl setup for "
                                f"{token_key} and HITL_ALLOWED_USERS."))
            settings = Settings.from_env({k: v for k, v in values.items()
                                          if k in ("HITL_DB", "HITL_AUDIT_LOG")})
    db, audit = settings.db_path, settings.audit_path
    try:
        resolved_db, resolved_audit = db.resolve(), audit.resolve()
        if (resolved_db == resolved_audit or resolved_db in resolved_audit.parents
                or resolved_audit in resolved_db.parents
                or (db.is_file() and audit.is_file() and db.samefile(audit))):
            checks.append(Check("paths", False, "Choose separate files for HITL_DB and HITL_AUDIT_LOG."))
    except (OSError, RuntimeError, ValueError):
        checks.append(Check("paths", False, "Check permissions and symlinks for HITL_DB and HITL_AUDIT_LOG."))
    slack = settings.channel == "slack"
    if slack and mode == "webhook":
        checks.append(Check("mode", False, "Slack uses Socket Mode. Run hitl doctor without --mode webhook."))
    if mode != "local" and slack:
        try:
            settings.require_slack()
            settings.require_allowlist()
            checks.append(Check("approvers", True, "Approver IDs configured."))
        except ConfigError as exc:
            checks.append(Check("config", False, str(exc)))
    elif mode != "local" and not any(c.name == "config" for c in checks):
        if not BOT_TOKEN_RE.fullmatch(settings.bot_token) or not settings.secret:
            checks.append(Check("token", False, "Run hitl setup with TELEGRAM_BOT_TOKEN from "
                                "@BotFather. Use Settings.from_env() to derive HITL_SECRET."))
        if not settings.allowed_users or min(settings.allowed_users) <= 0:
            checks.append(Check("approvers", False, "Run hitl setup. Set HITL_ALLOWED_USERS "
                                "to positive numeric Telegram user IDs."))
        else:
            checks.append(Check("approvers", True, "Approver IDs configured."))
        if settings.chat_id == 0:
            checks.append(Check("chat", False, "Set HITL_CHAT_ID to a nonzero ID or leave it blank."))
    if mode != "local" and not any(c.name == "config" for c in checks):
        for key, seconds in [("HITL_TIMEOUT", settings.default_timeout),
                             ("HITL_CONFIRM_WINDOW", settings.confirm_window)]:
            if not math.isfinite(seconds) or seconds <= 0:
                checks.append(Check(key, False, f"Set {key} to positive finite seconds."))
        if mode == "polling" and settings.poll_timeout < 0:
            checks.append(Check("poll", False, "Set HITL_POLL_TIMEOUT to nonnegative seconds."))
        if mode == "webhook" and not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", settings.webhook_secret):
            checks.append(Check("secret", False, "Use 1–256 letters, digits, _ or - for "
                                "HITL_WEBHOOK_SECRET or leave blank to derive it."))
    invalid = any(not c.ok for c in checks)
    if not any(c.name == "paths" for c in checks):
        bot_id = "" if mode == "local" else "slack" if slack else settings.bot_token.partition(":")[0]
        checks.extend([_storage(db, True, bot_id), _storage(audit, False)])
    if mode != "local" and not invalid:
        checks.extend(_slack(settings) if slack else _telegram(settings, mode))
    return DoctorReport(mode, tuple(checks), 2 if invalid else int(any(not c.ok for c in checks)))
