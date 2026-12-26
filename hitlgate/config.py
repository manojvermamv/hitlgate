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
    allowed_users: frozenset[int] = field(default_factory=frozenset)
    chat_id: int | None = None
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
        token = e.get("TELEGRAM_BOT_TOKEN", "").strip()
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
            allowed_users=_int_set(e.get("HITL_ALLOWED_USERS", "")),
            chat_id=_integer("HITL_CHAT_ID", chat_raw) if chat_raw else None,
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

    def require_telegram(self) -> None:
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
    def default_chat(self) -> int | None:
        if self.chat_id is not None:
            return self.chat_id
        return next(iter(sorted(self.allowed_users)), None)
