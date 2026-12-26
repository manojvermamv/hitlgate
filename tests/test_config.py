"""Configuration: placeholders fail clearly, real values parse, paths resolve."""

from __future__ import annotations

import pytest

from hitlgate.config import BOT_TOKEN_RE, ConfigError, Settings

TOKEN = "123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ"


def test_placeholder_token_is_rejected_with_a_useful_message() -> None:
    settings = Settings(bot_token="PASTE_YOUR_BOTFATHER_TOKEN_HERE", secret="x")
    with pytest.raises(ConfigError, match="placeholder"):
        settings.require_telegram()


def test_missing_token_is_rejected() -> None:
    with pytest.raises(ConfigError, match="not set"):
        Settings(secret="x").require_telegram()


def test_real_looking_token_passes() -> None:
    Settings(bot_token=TOKEN, secret="x").require_telegram()
    assert BOT_TOKEN_RE.match(TOKEN)


def test_non_numeric_allowlist_names_the_bad_value() -> None:
    with pytest.raises(ConfigError, match="numeric"):
        Settings.from_env({"HITL_ALLOWED_USERS": "PASTE_YOUR_NUMERIC_USER_ID"})


def test_from_env_parses_lists_timeout_and_derives_a_secret() -> None:
    settings = Settings.from_env(
        {
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "HITL_ALLOWED_USERS": "1, 2;3",
            "HITL_TIMEOUT": "30",
            "HITL_CHAT_ID": "-1001234",
        }
    )
    assert settings.allowed_users == frozenset({1, 2, 3})
    assert settings.default_timeout == 30
    assert settings.chat_id == -1001234
    assert settings.secret  # derived from the token when HITL_SECRET is empty


def test_default_chat_falls_back_to_lowest_allowlisted_user() -> None:
    settings = Settings(allowed_users=frozenset({900, 120}), chat_id=None)
    assert settings.default_chat == 120
    assert Settings(allowed_users=frozenset({900}), chat_id=42).default_chat == 42


def test_bad_timeout_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="HITL_TIMEOUT"):
        Settings.from_env({"HITL_TIMEOUT": "soon"})


def test_project_env_cannot_select_api_destination(tmp_path, monkeypatch):
    from hitlgate.config import load_env_file
    from hitlgate.cli import _parser, build_settings
    import os

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("HITL_API_BASE", raising=False)
    path = tmp_path / ".env.local"
    path.write_text("HITL_API_BASE=https://untrusted.invalid\n")
    args = _parser().parse_args(["telegram", "info"])
    assert build_settings(args).api_base == Settings().api_base
    load_env_file(path)
    assert "HITL_API_BASE" not in os.environ
    monkeypatch.setenv("HITL_API_BASE", "https://trusted.invalid")
    assert build_settings(args).api_base == "https://trusted.invalid"


def test_blank_storage_uses_local_defaults():
    from pathlib import Path
    from hitlgate import Settings

    settings = Settings.from_env({"HITL_DB": "", "HITL_AUDIT_LOG": ""})
    assert settings.db_path == Path("data/hitl.sqlite")
    assert settings.audit_path == Path("data/audit.jsonl")


def test_blank_poll_timeout_and_api_base_use_defaults():
    from hitlgate import Settings

    settings = Settings.from_env({"HITL_POLL_TIMEOUT": "", "HITL_API_BASE": " "})
    assert settings.poll_timeout == 25
    assert settings.api_base == "https://api.telegram.org"
