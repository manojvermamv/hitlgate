"""CLI: durations, exit codes, and the read-only commands (no Telegram needed)."""

from __future__ import annotations

import pytest

from hitlgate.cli import (
    EXIT_OK,
    EXIT_USAGE,
    main,
    parse_duration,
)


@pytest.mark.parametrize(
    "raw,expected",
    [("30m", 1800), ("90s", 90), ("2h", 7200), ("1d", 86400), ("45", 45), ("0.5", 0.5)],
)
def test_parse_duration(raw: str, expected: float) -> None:
    assert parse_duration(raw) == expected


@pytest.mark.parametrize("raw", ["", "abc", "m"])
def test_parse_duration_rejects_garbage(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_duration(raw)


def test_pending_on_an_empty_database(tmp_path, capsys) -> None:
    code = main(["--db", str(tmp_path / "db.sqlite"), "pending"])
    out = capsys.readouterr().out
    assert code == EXIT_OK
    assert "0 open" in out


def test_get_unknown_request(tmp_path, capsys) -> None:
    code = main(["--db", str(tmp_path / "db.sqlite"), "get", "nope"])
    assert code == EXIT_USAGE
    assert "no such request" in capsys.readouterr().err


def test_cancel_unknown_request(tmp_path, capsys) -> None:
    code = main(["--db", str(tmp_path / "db.sqlite"), "cancel", "nope"])
    assert code == EXIT_USAGE


def test_verify_chain_on_empty_database(tmp_path, capsys) -> None:
    code = main(["--db", str(tmp_path / "db.sqlite"), "verify-chain"])
    assert code == EXIT_OK
    assert "chain ok" in capsys.readouterr().out


def test_read_only_commands_work_with_a_placeholder_env(tmp_path, monkeypatch, capsys) -> None:
    """A half-filled .env must not block `pending`, `get`, `cancel` or `verify-chain`."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HITL_DB", raising=False)
    monkeypatch.delenv("HITL_AUDIT_LOG", raising=False)
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=PASTE_YOUR_BOTFATHER_TOKEN_HERE\n"
        "HITL_ALLOWED_USERS=PASTE_YOUR_NUMERIC_USER_ID\n",
        encoding="utf-8",
    )
    assert main(["pending"]) == EXIT_OK
    assert "0 open" in capsys.readouterr().out
    assert main(["verify-chain"]) == EXIT_OK


def test_ask_with_a_placeholder_env_fails_with_exit_2(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ("TELEGRAM_BOT_TOKEN", "HITL_ALLOWED_USERS", "HITL_SECRET", "HITL_DB"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=PASTE_YOUR_BOTFATHER_TOKEN_HERE\n"
        "HITL_ALLOWED_USERS=PASTE_YOUR_NUMERIC_USER_ID\n",
        encoding="utf-8",
    )
    code = main(["ask", "Deploy?"])
    assert code == EXIT_USAGE
    assert "config:" in capsys.readouterr().err
