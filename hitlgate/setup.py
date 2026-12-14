"""Interactive local setup shared by the CLI and Python callers."""

from __future__ import annotations

import getpass
import os
import sys
import tempfile
import warnings
from pathlib import Path

from .config import ConfigError, Settings, read_env_file
from .doctor import DoctorReport, doctor


def setup(*, mode: str = "polling") -> DoctorReport:
    """Prompt on a terminal, save confirmed edits and return the preflight."""
    if mode not in ("polling", "webhook"):
        raise ConfigError("Setup supports polling or webhook mode.")
    if not sys.stdin.isatty():
        raise ConfigError("Setup needs a terminal. For CI inject secrets and run hitl doctor --json.")
    path = Path(".env.local")
    if path.is_symlink():
        raise ConfigError("Refusing to replace a symlink. Edit .env.local directly.")
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    local = read_env_file(path)
    changes = {}
    print("Open @BotFather and use /newbot if needed. Press Start in your bot's chat.")
    print("Use your numeric Telegram user ID (available from @userinfobot).")
    print("Keep .env.local out of version control. Only run setup in a trusted directory.")
    print("Enter keeps the current value. Type - to clear an optional value.")
    fields = [
        ("TELEGRAM_BOT_TOKEN", "Bot token from @BotFather (hidden)"),
        ("HITL_ALLOWED_USERS", "Approver user IDs (numeric, comma-separated)"),
        ("HITL_CHAT_ID", "Chat ID (optional, defaults to the lowest approver ID)"),
    ]
    if mode == "webhook":
        fields.append(("HITL_PUBLIC_URL", "Public HTTPS webhook URL (optional)"))
    try:
        for key, label in fields:
            if key in os.environ:
                print(f"{key} comes from the environment. Change it there if needed.")
                continue
            prompt = label + (" [configured]" if local.get(key) else "") + ": "
            if key == "TELEGRAM_BOT_TOKEN":
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    value = getpass.getpass(prompt)
            else:
                value = input(prompt)
            value = value.strip()
            if value:
                if any(c in value for c in "\r\n\x00") or " #" in value:
                    raise ConfigError(f"Invalid input for {key}.")
                changes[key] = "" if value == "-" and key in ("HITL_CHAT_ID", "HITL_PUBLIC_URL") else value
        env = {**read_env_file(Path(".env")), **local, **changes, **os.environ}
        settings = Settings.from_env(env)
        settings.require_telegram()
        settings.require_allowlist()
        if min(settings.allowed_users) <= 0 or settings.chat_id == 0:
            raise ConfigError("Use positive user IDs and a nonzero chat ID.")
        if mode == "webhook" and settings.public_url and not settings.public_url.startswith("https://"):
            raise ConfigError("HITL_PUBLIC_URL must use HTTPS.")
        if changes:
            print("Update .env.local keys only:", ", ".join(changes))
            if input("Save these changes to .env.local? [y/N] ").strip().lower() not in ("y", "yes"):
                raise ConfigError("Setup cancelled. No changes saved.")
            _save(path, original, changes)
            print("Saved .env.local. Checking setup now.")
    except (EOFError, getpass.GetPassWarning):
        raise ConfigError("Setup needs a terminal with hidden input. No changes saved.") from None
    return doctor(settings, mode=mode)


def _save(path: Path, original: str, changes: dict[str, str]) -> None:
    lines = original.splitlines()
    for index, line in enumerate(lines):
        key, sep, _ = line.partition("=")
        if sep and key.strip() in changes:
            lines[index] = f"{key.strip()}={changes.pop(key.strip())}"
    lines.extend(f"{key}={value}" for key, value in changes.items())
    tmp = tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8",
                                      prefix=".env.", suffix=".local", delete=False)
    try:
        with tmp:
            tmp.write("\n".join(lines) + "\n")
        if path.is_symlink() or (path.read_text(encoding="utf-8") if path.exists() else "") != original:
            raise ConfigError(".env.local changed during setup. Retry to keep the new edits.")
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
