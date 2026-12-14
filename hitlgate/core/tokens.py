"""One-time action tokens and their Telegram callback payloads.

A token is short, random, single-use, and stored only as a SHA-256 hash. The
callback data carries ``hg1:<token>:<index>:<sig>`` so flipping the option index
(or inventing a token) fails the HMAC check before it ever reaches the store.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass

PREFIX = "hg1"
TOKEN_BYTES = 9  # 12 url-safe chars
SIG_HEX = 10
MAX_CALLBACK_BYTES = 64


def new_token() -> str:
    """A fresh one-time token (12 characters)."""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _signature(secret: str, token: str, index: int) -> str:
    message = f"{token}:{index}".encode()
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()[:SIG_HEX]


def callback_data(secret: str, token: str, index: int) -> str:
    """Build Telegram ``callback_data``; always under the 64-byte limit."""
    data = f"{PREFIX}:{token}:{index}:{_signature(secret, token, index)}"
    if len(data.encode("utf-8")) > MAX_CALLBACK_BYTES:  # pragma: no cover - guarded
        raise ValueError("callback_data exceeds Telegram's 64-byte limit")
    return data


@dataclass(frozen=True)
class Press:
    token: str
    index: int


def parse_callback(secret: str, data: str) -> Press | None:
    """Verify and decode ``callback_data``. None on anything unexpected."""
    if not data or len(data.encode("utf-8")) > MAX_CALLBACK_BYTES:
        return None
    parts = data.split(":")
    if len(parts) != 4 or parts[0] != PREFIX:
        return None
    _, token, raw_index, signature = parts
    if not token or not raw_index.isdigit():
        return None
    index = int(raw_index)
    if not hmac.compare_digest(signature, _signature(secret, token, index)):
        return None
    return Press(token=token, index=index)
