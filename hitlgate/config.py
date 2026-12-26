"""Settings from the environment, with an optional local .env file."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

BOT_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")


class ConfigError(Exception):
    """A required setting is missing or malformed."""


def load_env_file(path: Path) -> int:
    """Load KEY=VALUE pairs into os.environ without overriding real env vars.

    Returns how many keys were set. Blank lines and ``#`` comments are skipped.
    """
    loaded = 0
    for key, value in read_env_file(path).items():
        if key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def read_env_file(path: Path) -> dict[str, str]:
    """Read the same first-value-wins format without changing the process."""
    values = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.split(" #")[0].strip().strip('"').strip("'")
        # The API host receives the bot token. Only trust explicit process/SDK settings.
        if key and key.upper() != "HITL_API_BASE":
            values.setdefault(key, value)
    return values


def _integer(key: str, value: str) -> int:
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer.") from exc


SLACK_BOT_TOKEN_RE = re.compile(r"xoxb-[A-Za-z0-9-]{20,}")
SLACK_APP_TOKEN_RE = re.compile(r"xapp-[A-Za-z0-9-]{20,}")
_SLACK_USER = re.compile(r"[UW][A-Z0-9]{5,}")
_SLACK_CHAT = re.compile(r"[CDGUW][A-Z0-9]{5,}")
CHANNELS = ("telegram", "slack")


def _slack_users(raw: str) -> frozenset[str]:
    ids = frozenset(part.strip() for part in raw.replace(";", ",").split(",") if part.strip())
    if not all(_SLACK_USER.fullmatch(i) for i in ids):
        raise ConfigError("HITL_ALLOWED_USERS must contain Slack member IDs such as U012AB3CD. "
                          "Open a profile in Slack, choose the three dots, then Copy member ID.")
    return ids


def _slack_chat(raw: str) -> str:
    if not _SLACK_CHAT.fullmatch(raw):
        raise ConfigError("HITL_CHAT_ID must be a Slack channel or member ID such as C012AB3CD.")
    return raw


def _int_set(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError as exc:
            raise ConfigError(
                "HITL_ALLOWED_USERS must contain numeric Telegram user IDs. "
                "Use your ID from @userinfobot."
            ) from exc
    return frozenset(ids)


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(default="", repr=False)
    allowed_users: frozenset[int | str] = field(default_factory=frozenset)
    chat_id: int | str | None = None
    db_path: Path = Path("data/hitl.sqlite")
    audit_path: Path = Path("data/audit.jsonl")
    secret: str = field(default="", repr=False)
    default_timeout: float = 600.0
    api_base: str = "https://api.telegram.org"
    poll_timeout: int = 25
    log_level: str = "info"
    confirm_window: float = 120.0
    webhook_secret: str = field(default="", repr=False)
    public_url: str = field(default="", repr=False)
    bot_name: str = ""
    bot_mode: str = ""
    channel: str = "telegram"
    app_token: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        # A webhook secret is always derived, so a missing value is never a mode
        # where the endpoint accepts unauthenticated requests.
        if not self.webhook_secret and self.secret:
            digest = hashlib.sha256(f"hitlgate-webhook:{self.secret}".encode()).hexdigest()
            object.__setattr__(self, "webhook_secret", digest[:48])

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        if env is None and "HITL_BOT" in os.environ:
            from .registry import BotRegistry
            return BotRegistry.load().settings(os.environ["HITL_BOT"])
        e = os.environ if env is None else env
        channel = e.get("HITL_CHANNEL", "").strip().lower() or "telegram"
        if channel not in CHANNELS:
            raise ConfigError("HITL_CHANNEL must be telegram or slack.")
        slack = channel == "slack"
        token = e.get("SLACK_BOT_TOKEN" if slack else "TELEGRAM_BOT_TOKEN", "").strip()
        users_raw = e.get("HITL_ALLOWED_USERS", "")
        secret = e.get("HITL_SECRET", "").strip()
        if not secret and token:
            digest = hashlib.sha256(f"hitlgate:{token}".encode()).hexdigest()
            secret = digest[:40]
        timeout_raw = e.get("HITL_TIMEOUT", "600").strip() or "600"
        try:
            timeout = float(timeout_raw)
        except ValueError as exc:
            raise ConfigError("HITL_TIMEOUT must be a number.") from exc
        chat_raw = e.get("HITL_CHAT_ID", "").strip()
        confirm_raw = e.get("HITL_CONFIRM_WINDOW", "120").strip() or "120"
        try:
            confirm_window = float(confirm_raw)
        except ValueError as exc:
            raise ConfigError(
                "HITL_CONFIRM_WINDOW must be a number."
            ) from exc
        return cls(
            bot_token=token,
            allowed_users=_slack_users(users_raw) if slack else _int_set(users_raw),
            chat_id=None if not chat_raw else
            _slack_chat(chat_raw) if slack else _integer("HITL_CHAT_ID", chat_raw),
            channel=channel,
            app_token=e.get("SLACK_APP_TOKEN", "").strip() if slack else "",
            db_path=Path(e.get("HITL_DB") or "data/hitl.sqlite"),
            audit_path=Path(e.get("HITL_AUDIT_LOG") or "data/audit.jsonl"),
            secret=secret,
            default_timeout=timeout,
            api_base=(e.get("HITL_API_BASE", "").strip() or "https://api.telegram.org").rstrip("/"),
            poll_timeout=_integer("HITL_POLL_TIMEOUT", e.get("HITL_POLL_TIMEOUT", "").strip() or "25"),
            log_level=e.get("HITL_LOG_LEVEL", "info").lower(),
            confirm_window=confirm_window,
            webhook_secret=e.get("HITL_WEBHOOK_SECRET", "").strip(),
            public_url=e.get("HITL_PUBLIC_URL", "").strip().rstrip("/"),
        )

    # -- validation ---------------------------------------------------------

    def require_slack(self) -> None:
        if self.channel != "slack":
            raise ConfigError("Set HITL_CHANNEL=slack to use Slack.")
        if not SLACK_BOT_TOKEN_RE.fullmatch(self.bot_token):
            raise ConfigError("SLACK_BOT_TOKEN is missing or invalid. Use the Bot User OAuth Token (xoxb-...).")
        if not SLACK_APP_TOKEN_RE.fullmatch(self.app_token):
            raise ConfigError("SLACK_APP_TOKEN is missing or invalid. Use an app-level token (xapp-...) "
                              "with the connections:write scope.")
        if not self.secret:
            raise ConfigError("HITL_SECRET could not be derived; set it explicitly.")

    def require_telegram(self) -> None:
        if self.channel != "telegram":
            raise ConfigError("This feature is for Telegram, but HITL_CHANNEL selects another channel.")
        if not self.bot_token:
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN is not set. Set it in the environment or .env.local for the CLI."
            )
        if not BOT_TOKEN_RE.match(self.bot_token):
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN does not look like a bot token "
                "(expected '<digits>:<letters>'). Replace the placeholder in .env.local or the environment "
                "with the token @BotFather gave you."
            )
        if not self.secret:
            raise ConfigError("HITL_SECRET could not be derived; set it explicitly.")

    def require_allowlist(self) -> None:
        if not self.allowed_users:
            raise ConfigError(
                "HITL_ALLOWED_USERS is empty. Nothing would be approvable; refusing to start."
            )

    @property
    def database_owner(self) -> str:
        if self.channel == "slack":
            # Slack tokens are opaque. Bind offline without persisting the credential.
            return "slack:" + hashlib.sha256(self.bot_token.encode()).hexdigest()
        return self.bot_token.partition(":")[0]

    @property
    def default_chat(self) -> int | str | None:
        if self.chat_id is not None:
            return self.chat_id
        return next(iter(sorted(self.allowed_users)), None)
