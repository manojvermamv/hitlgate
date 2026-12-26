import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from hitlgate import doctor
from hitlgate.cli import main
from hitlgate.channels.telegram import BotApi
from hitlgate.channels.base import ChannelError


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("HITL_") or key == "TELEGRAM_BOT_TOKEN":
            monkeypatch.delenv(key)
    calls = []
    results = {"getMe": {"is_bot": True}, "getChat": {"type": "private", "id": 111},
               "getWebhookInfo": {"url": ""}}

    def call(self, method, payload=None, timeout=None):
        calls.append(method)
        result = results[method]
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(BotApi, "call", call)
    return calls, results


def test_doctor_no_listener_or_files(settings, isolated):
    assert doctor(settings).ready
    assert isolated[0] == ["getMe", "getChat", "getWebhookInfo"]
    assert not list(Path.cwd().iterdir())


def test_missing_setup_json(isolated, capsys):
    Path(".env").write_text("HITL_ALLOWED_USERS=PASTE_YOUR_NUMERIC_USER_ID\n")
    assert main(["doctor", "--json"]) == 2
    out = capsys.readouterr().out
    assert not json.loads(out)["ready"]
    assert "TELEGRAM_BOT_TOKEN" in out and "HITL_ALLOWED_USERS" in out
    assert "hitl setup" in out and "PASTE_" not in out
    assert not isolated[0]


def test_local_override(isolated, capsys):
    assert main(["--db", "a", "--audit-log", "a", "doctor", "--mode", "local"]) == 2
    assert main(["doctor", "--mode", "local"]) == 0
    assert not isolated[0]


def test_storage_problems(settings):
    settings.db_path.write_text("broken")
    settings.audit_path.mkdir()
    report = doctor(settings)
    assert not report.ready
    assert {c.name for c in report.checks if not c.ok} == {"sqlite", "audit"}
    assert settings.db_path.read_text() == "broken"


def test_webhook_and_chat(settings, isolated):
    results = isolated[1]
    results["getWebhookInfo"] = {"url": "https://host/private"}
    assert not doctor(settings).ready
    assert doctor(settings, mode="webhook").ready
    assert not doctor(replace(settings, public_url="https://host/wrong"), mode="webhook").ready
    results["getChat"] = {"type": "private", "id": 222}
    assert not doctor(replace(settings, chat_id=222), mode="webhook").ready
    results["getChat"] = {"type": "supergroup", "id": -123}
    assert doctor(replace(settings, chat_id=-123), mode="webhook").ready


def test_errors_are_safe(settings, isolated, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", settings.bot_token)
    monkeypatch.setenv("HITL_ALLOWED_USERS", "111")
    isolated[1]["getMe"] = ChannelError(settings.bot_token)
    assert main(["doctor", "--json"]) == 1
    out = capsys.readouterr().out
    assert settings.bot_token not in out and not json.loads(out)["ready"]
    assert isolated[0] == ["getMe"]
    monkeypatch.setenv("HITL_CHAT_ID", "sensitive")
    assert main(["doctor", "--json"]) == 2
    out = capsys.readouterr().out
    assert "sensitive" not in out and "HITL_CHAT_ID" in out


@pytest.mark.parametrize("args", [["setup"], ["doctor", "--setup"]])
def test_setup(args, settings, monkeypatch, capsys):
    path = Path(".env.local")
    path.write_text("# keep\nHITL_TIMEOUT=45\nHITL_ALLOWED_USERS=\n")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt: settings.bot_token)
    answers = iter(["111", "", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(args) == 0
    assert settings.bot_token not in capsys.readouterr().out
    assert "# keep\nHITL_TIMEOUT=45\nHITL_ALLOWED_USERS=111" in path.read_text()
    assert settings.bot_token in path.read_text()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    assert main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"]


def test_no_unattended_writes(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(["doctor", "--setup"]) == 2
    assert not Path(".env.local").exists()


def test_setup_cancel_keeps_existing_file(monkeypatch, settings):
    path = Path(".env.local")
    path.write_text("HITL_ALLOWED_USERS=111\n")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt: settings.bot_token)
    answers = iter(["", "", "n"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["setup"]) == 2
    assert path.read_text() == "HITL_ALLOWED_USERS=111\n"


def test_webhook_setup_does_not_copy_env_secrets(monkeypatch, settings, isolated):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", settings.bot_token)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["111", "", "https://host/webhook", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["setup", "--mode", "webhook"]) == 1
    saved = Path(".env.local").read_text()
    assert "TELEGRAM_BOT_TOKEN" not in saved
    assert "HITL_PUBLIC_URL=https://host/webhook" in saved
    assert isolated[0] == ["getMe", "getChat", "getWebhookInfo"]


def test_broken_env_json(capsys):
    Path(".env.local").write_bytes(b"\xff")
    assert main(["doctor", "--json"]) == 2
    assert not json.loads(capsys.readouterr().out)["ready"]


def test_missing_chat_guidance(settings, isolated):
    isolated[1]["getChat"] = ChannelError("secret")
    report = doctor(settings)
    assert report.exit_code == 1 and "Start" in str(report.to_dict())
    assert "secret" not in str(report.to_dict())


def test_httpx_log_does_not_expose_token(settings, caplog, monkeypatch):
    import logging
    import httpx

    # Exercise httpx's actual URL formatting, even for a Python-only caller.
    with caplog.at_level(logging.INFO, logger="httpx"):
        doctor(settings)
        logging.getLogger("httpx").info("POST %s", httpx.URL("https://example.org/bot" + settings.bot_token))
    assert settings.bot_token not in caplog.text


def test_sqlite_loop_is_reported(settings):
    settings.db_path.symlink_to(settings.db_path)
    assert doctor(settings).exit_code != 0


def test_slack_setup_from_env_rejects_webhook_before_prompting(monkeypatch, capsys):
    Path(".env").write_text("HITL_CHANNEL=slack\n")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    assert main(["setup", "--mode", "webhook"]) == 2
    assert "Socket Mode" in capsys.readouterr().err
    assert not Path(".env.local").exists()
