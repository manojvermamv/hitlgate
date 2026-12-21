"""Named Telegram profiles for one trusted operating-system user."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import tomllib
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .config import ConfigError, Settings


def _xdg(key: str, fallback: str) -> Path:
    base = Path(os.environ.get(key, ""))
    return (base if base.is_absolute() else Path.home() / fallback) / "hitlgate"


def _locations(home: Path | None) -> tuple[Path, Path]:
    """Return the state directory and configuration file without moving existing data."""
    config = state = None
    if home is not None:
        root = Path(home).absolute()
    elif "HITL_HOME" in os.environ:
        root = Path(os.environ["HITL_HOME"]).expanduser()
        if not root.is_absolute():
            raise ConfigError("HITL_HOME must be an absolute directory.")
    elif os.name == "nt":
        root = Path(os.environ["LOCALAPPDATA"]) / "hitlgate"
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support" / "hitlgate"
    else:
        root = _xdg("XDG_DATA_HOME", ".local/share")
        config = _xdg("XDG_CONFIG_HOME", ".config")
        state = _xdg("XDG_STATE_HOME", ".local/state")
    legacy = root / "bots.json"
    current = (config or root) / "bots.toml"
    if legacy.exists() or legacy.is_symlink():
        if current.exists():
            raise ConfigError("Both bots.json and bots.toml exist. Keep one active registry.")
        return root, legacy
    return state or root, current


def _serialize(profiles: dict, path: Path) -> str:
    if path.suffix == ".json":
        return json.dumps(profiles, indent=2, sort_keys=True) + "\n"
    # The fixed schema uses only basic strings, integers and integer arrays.
    lines = []
    for name, item in sorted(profiles.items()):
        lines.append(f"[bots.{name}]")
        for key, value in sorted(item.items()):
            if value is not None:
                lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
        lines.append("")
    raw = "\n".join(lines)
    try:
        tomllib.loads(raw)
    except ValueError:
        raise ConfigError("Invalid profile value. Registry unchanged.") from None
    return raw


@contextmanager
def exclusive(path: Path):
    """A nonblocking OS lock released even on process death."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ConfigError(f"{path.name} is busy. Check for another listener or editor.") from exc
        yield


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ConfigError("Duplicate name or field in bots.json.")
    return obj


def _validate(profiles):
    if not isinstance(profiles, dict):
        raise ConfigError("Expected a bot profile mapping.")
    seen = set()
    endpoints = set()
    for name, item in profiles.items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", name):
            raise ConfigError("Use a lowercase bot name starting with a letter (max 48 characters).")
        if not isinstance(item, dict) or set(item) - {
            "bot_id", "token", "token_env", "allowed_users", "chat_id", "mode", "public_url"
        }:
            raise ConfigError(f"{name}: invalid profile fields. Storage is assigned automatically.")
        number = item.get("bot_id")
        if type(number) is not int or number <= 0 or number in seen:
            raise ConfigError(f"{name}: duplicate or invalid Telegram bot identity.")
        seen.add(number)
        url = item.get("public_url")
        if item.get("mode") == "webhook" and isinstance(url, str) and url:
            if url in endpoints:
                raise ConfigError(f"{name}: webhook URL already assigned to another bot.")
            endpoints.add(url)


class BotRegistry:
    def __init__(self, home: Path, profiles: dict, path: Path):
        _validate(profiles)
        self.home = home
        self.path = path
        self._profiles = profiles

    @classmethod
    def load(cls, home: Path | None = None) -> BotRegistry:
        return cls._read(*_locations(home))

    @classmethod
    def _read(cls, home: Path, path: Path) -> BotRegistry:
        if path.is_symlink():
            raise ConfigError("Refusing a symlink for the bot registry.")
        try:
            raw = path.read_text(encoding="utf-8")
            if path.suffix == ".json":
                profiles = json.loads(raw, object_pairs_hook=_unique_keys)
            else:
                parsed = tomllib.loads(raw)
                if set(parsed) - {"bots"}:
                    raise ConfigError("Use [bots.NAME] sections in bots.toml.")
                profiles = parsed.get("bots", {})
        except FileNotFoundError:
            profiles = {}
        except (ValueError, OSError) as exc:
            raise ConfigError(f"Cannot read {path.name}. Check permissions and syntax.") from exc
        registry = cls(home, profiles, path)
        if os.name == "posix" and any("token" in p for p in profiles.values()) and path.stat().st_mode & 0o077:
            raise ConfigError(f"Private bot tokens require chmod 600 on {path.name}.")
        return registry

    @property
    def names(self):
        return sorted(self._profiles)

    def profile(self, name):
        if name not in self._profiles:
            raise ConfigError("Unknown bot. Check hitl bot list or use hitl bot add NAME.")
        return self._profiles[name].copy()

    def paths(self, name):
        root = self.home / str(self.profile(name)["bot_id"])
        paths = (root / "hitl.sqlite", root / "audit.jsonl")
        if root.is_symlink() or any(p.is_symlink() or (p.exists() and p.stat().st_nlink > 1)
                                    for p in paths):
            raise ConfigError(f"{name}: linked bot storage is unsafe.")
        return paths

    def settings(self, name: str, *, local: bool = False) -> Settings:
        db, audit = self.paths(name)
        if local:
            return Settings(db_path=db, audit_path=audit, bot_name=name)
        p = self.profile(name)
        key = p.get("token_env")
        if ("token" in p) == ("token_env" in p) or ("token_env" in p and
                (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key))):
            raise ConfigError(f"{name}: configure exactly one token or token_env.")
        token = os.environ.get(key) if key else p.get("token")
        if not isinstance(token, str) or not token:
            raise ConfigError(f"{name}: supply the registered token environment variable.")
        if token.partition(":")[0] != str(p["bot_id"]):
            raise ConfigError(f"{name}: token does not match the registered bot identity.")
        users = p.get("allowed_users")
        chat = p.get("chat_id")
        mode = p.get("mode", "polling")
        url = p.get("public_url", "")
        if not isinstance(users, list) or not users or any(type(u) is not int or u <= 0 for u in users):
            raise ConfigError(f"{name}: configure positive approver IDs.")
        if chat is not None and (type(chat) is not int or not chat or (chat > 0 and chat not in users)):
            raise ConfigError(f"{name}: use a group or an allowed private recipient.")
        if mode not in ("polling", "webhook") or not isinstance(url, str) or (
                url and not url.startswith("https://")):
            raise ConfigError(f"{name}: check delivery mode and HTTPS webhook URL.")
        # Never merge project .env files or unrelated credentials into a named profile.
        settings = Settings.from_env({"TELEGRAM_BOT_TOKEN": token})
        settings.require_telegram()
        return replace(settings, allowed_users=frozenset(users), chat_id=chat, db_path=db,
                       audit_path=audit, public_url=url, bot_name=name, bot_mode=mode)

    def candidate(self, name, item):
        updated = BotRegistry(self.home, {**self._profiles, name: item}, self.path)
        if name in self.names and item["bot_id"] != self.profile(name)["bot_id"]:
            raise ConfigError("Register a different bot under a new name.")
        return updated

    def save(self, name, item):
        updated = self.candidate(name, item)
        updated.settings(name)
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        with exclusive(self.home / str(item["bot_id"]) / "polling.lock"):
            self._write(updated._profiles)

    def remove(self, name):
        db, _ = self.paths(name)
        with exclusive(db.parent / "polling.lock"):
            self._write({n: p for n, p in self._profiles.items() if n != name})

    def _write(self, profiles):
        with exclusive(self.path.parent / "registry.lock"):
            if self._read(self.home, self.path)._profiles != self._profiles:
                raise ConfigError("Registry changed. Reload before saving.")
            tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False)
            try:
                with tmp:
                    tmp.write(_serialize(profiles, self.path))
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
                self._profiles = self._read(self.home, self.path)._profiles
            finally:
                Path(tmp.name).unlink(missing_ok=True)
