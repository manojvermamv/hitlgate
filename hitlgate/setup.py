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
from .registry import BotRegistry


def setup(*, mode: str | None = None, bot: str | None = None, channel: str | None = None) -> DoctorReport:
    """Prompt on a terminal, save confirmed edits and return the preflight."""
    name = os.environ.get("HITL_BOT") if bot is None else bot
    if channel == "slack" and (name is not None or mode == "webhook"):
        raise ConfigError("Slack setup supports one app per directory, over Socket Mode.")
    if name is not None:
        return configure_bot(BotRegistry.load(), name, mode)
    mode = mode or "polling"
    if mode not in ("polling", "webhook"):
        raise ConfigError("Setup supports polling or webhook mode.")
    if not sys.stdin.isatty():
        raise ConfigError("Setup needs a terminal. For CI inject secrets and run hitl doctor --json.")
    path = Path(".env.local")
    if path.is_symlink():
        raise ConfigError("Refusing to replace a symlink. Edit .env.local directly.")
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    local = read_env_file(path)
    print("Keep .env.local out of version control. Only run setup in a trusted directory.")
    defaults = read_env_file(Path(".env"))
    exported = os.environ.get("HITL_CHANNEL", "").strip().lower()
    if channel and exported and channel != exported:
        raise ConfigError("Change the exported HITL_CHANNEL to match --channel first.")
    channel = (channel or exported or local.get("HITL_CHANNEL") or defaults.get("HITL_CHANNEL") or "telegram").strip().lower()
    if channel == "slack" and mode == "webhook":
        raise ConfigError("Slack uses Socket Mode. Remove --mode webhook.")
    changes = _prompt(mode, local, os.environ, channel=channel)
    if (local.get("HITL_CHANNEL") or defaults.get("HITL_CHANNEL") or "telegram") != channel:
        changes["HITL_CHANNEL"] = channel
    try:
        env = {**defaults, **local, **changes, **os.environ}
        settings = Settings.from_env(env)
        slack = settings.channel == "slack"
        settings.require_slack() if slack else settings.require_telegram()
        settings.require_allowlist()
        if not slack and (min(settings.allowed_users) <= 0 or settings.chat_id == 0):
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


def _prompt(mode, local, external, *, default_mode=None, channel="telegram"):
    changes = {}
    if channel == "slack":
        from .channels.slack.manifest import create_app_url
        print("Create the Slack app from this link, then install it to your workspace:")
        print(create_app_url())
        print("Basic Information > App-Level Tokens: generate one with the connections:write scope.")
        print("Your member ID: open your Slack profile, choose the three dots, then Copy member ID.")
    else:
        print("Open @BotFather and use /newbot if needed. Press Start in your bot's chat.")
        print("Use your numeric Telegram user ID (available from @userinfobot).")
    print("Enter keeps the current value. Type - to clear an optional value.")
    fields = [
        ("TELEGRAM_BOT_TOKEN", "Bot token from @BotFather (hidden)"),
        ("HITL_ALLOWED_USERS", "Approver user IDs (numeric, comma-separated)"),
        ("HITL_CHAT_ID", "Chat ID (optional, defaults to the lowest approver ID)"),
    ]
    if channel == "slack":
        fields = [
            ("SLACK_BOT_TOKEN", "Bot User OAuth Token, xoxb-... (hidden)"),
            ("SLACK_APP_TOKEN", "App-level token, xapp-... (hidden)"),
            ("HITL_ALLOWED_USERS", "Approver member IDs (comma-separated)"),
            ("HITL_CHAT_ID", "Channel ID (optional, defaults to a DM with the lowest sorted member ID)"),
        ]
    if mode is None:
        fields.append(("mode", f"Delivery mode (polling/webhook) [{default_mode}]"))
    if mode == "webhook" or mode is None:
        fields.append(("HITL_PUBLIC_URL", "Public HTTPS webhook URL (optional)"))
    try:
        for key, label in fields:
            if key == "mode":
                mode = input(label + ": ").strip().lower() or default_mode
                if mode not in ("polling", "webhook"):
                    raise ConfigError("Choose polling or webhook.")
                changes[key] = mode
                continue
            if key == "HITL_PUBLIC_URL" and mode != "webhook":
                continue
            if key in external:
                print(f"{key} comes from the environment. Change it there if needed.")
                continue
            prompt = label + (" [configured]" if local.get(key) else "") + ": "
            if key.endswith("_TOKEN"):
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
        return changes
    except (EOFError, getpass.GetPassWarning):
        raise ConfigError("Setup needs a terminal with hidden input. No changes saved.") from None


def configure_bot(registry, name, mode=None, token_env=None):
    """Validate a proposed registration before replacing the private registry."""
    if mode == "local":
        raise ConfigError("Interactive bot setup requires polling or webhook mode.")
    if not sys.stdin.isatty():
        raise ConfigError("Bot setup requires an interactive terminal.")
    old = registry.profile(name) if name in registry.names else {}
    default_mode = old.get("mode", "polling")
    token_env = token_env or old.get("token_env")
    local = {
        "TELEGRAM_BOT_TOKEN": old.get("token", ""),
        "HITL_ALLOWED_USERS": ",".join(map(str, old.get("allowed_users", []))),
        "HITL_CHAT_ID": str(old.get("chat_id") or ""),
        "HITL_PUBLIC_URL": old.get("public_url", ""),
    }
    if token_env and not os.environ.get(token_env):
        raise ConfigError("Export the selected token environment variable first.")
    external = {"TELEGRAM_BOT_TOKEN": os.environ[token_env]} if token_env else {}
    print(f"Configuring {name}. Changes apply after restarting listeners.")
    values = {**local, **_prompt(mode, local, external, default_mode=default_mode), **external}
    mode = values.pop("mode", mode)
    settings = Settings.from_env(values)
    settings.require_telegram()
    item = dict(bot_id=int(settings.bot_token.split(":")[0]), mode=mode,
                allowed_users=sorted(settings.allowed_users), chat_id=settings.chat_id,
                public_url=settings.public_url)
    if token_env:
        item["token_env"] = token_env
    else:
        item["token"] = settings.bot_token
    candidate = registry.candidate(name, item)
    report = doctor(candidate.settings(name), mode=mode)
    for check in report.checks:
        print(f"[{'ok' if check.ok else 'FAIL'}] {check.message}")
    if not all(c.ok or c.name == "updates" for c in report.checks):
        print("Checks failed. Registry unchanged.")
        return report
    if not report.ready:
        print("Update registration needs attention. Saving will not switch Telegram modes.")
    if not token_env:
        print(f"The token will be saved in plaintext in your private {registry.path.name}.")
    if input(f"Save {name} in the registry? [y/N] ").lower() not in ("y", "yes"):
        raise ConfigError("Cancelled. Registry unchanged.")
    registry.save(name, item)
    print(f"Saved {name}.")
    return report
