"""Tokens: single use, signed callback data, Telegram's 64-byte limit."""

from __future__ import annotations

from hitlgate.core.tokens import (
    MAX_CALLBACK_BYTES,
    callback_data,
    new_token,
    parse_callback,
    token_hash,
)

SECRET = "unit-test-secret"


def test_tokens_are_random_and_short() -> None:
    tokens = {new_token() for _ in range(200)}
    assert len(tokens) == 200
    assert all(8 <= len(t) <= 16 for t in tokens)


def test_token_hash_is_stable_and_not_the_token() -> None:
    token = "abc123xyz"
    assert token_hash(token) == token_hash(token)
    assert token_hash(token) != token
    assert len(token_hash(token)) == 64


def test_callback_roundtrip() -> None:
    token = new_token()
    data = callback_data(SECRET, token, 1)
    press = parse_callback(SECRET, data)
    assert press is not None
    assert press.token == token
    assert press.index == 1
    assert len(data.encode()) <= MAX_CALLBACK_BYTES


def test_index_cannot_be_flipped() -> None:
    token = new_token()
    data = callback_data(SECRET, token, 1)
    forged = data.replace(":1:", ":0:")
    assert parse_callback(SECRET, forged) is None


def test_token_cannot_be_swapped() -> None:
    data = callback_data(SECRET, new_token(), 0)
    parts = data.split(":")
    parts[1] = new_token()
    assert parse_callback(SECRET, ":".join(parts)) is None


def test_wrong_secret_is_rejected() -> None:
    data = callback_data(SECRET, new_token(), 0)
    assert parse_callback("other-secret", data) is None


def test_garbage_is_rejected() -> None:
    for bad in ["", "nonsense", "hg1:tok:0", "hg1::0:abc", "hg1:tok:x:abc", "hg2:tok:0:abc"]:
        assert parse_callback(SECRET, bad) is None
