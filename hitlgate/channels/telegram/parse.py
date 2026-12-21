"""Telegram update -> event. Pure functions, no I/O, no store.

``telegram.parse_event`` is the only place that knows the shape of a Telegram
update. Everything downstream works with ``PressEvent`` and ``TextEvent``.
"""

from __future__ import annotations

import hmac
from typing import Any

from ...core.handle import PressEvent, TextEvent
from ...core.tokens import parse_callback

SECRET_HEADER = "x-telegram-bot-api-secret-token"


def telegram_update_id(update: object) -> int | None:
    """Only real integer IDs can safely identify retries across Telegram runners."""
    value = update.get("update_id") if isinstance(update, dict) else None
    return value if type(value) is int and value >= 0 else None


def constant_time_equals(left: str, right: str) -> bool:
    """Compare two secrets without leaking their common prefix length."""
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def sender(origin: dict[str, Any]) -> tuple[int | None, str | None]:
    user = origin.get("from") or {}
    name = user.get("username") or user.get("first_name") or user.get("title")
    actor_id = user.get("id")
    return (int(actor_id) if actor_id is not None else None), name


def parse_event(update: dict[str, Any], secret: str) -> PressEvent | TextEvent | None:
    """Decode one Telegram update, or None when it is not an answer."""
    # Malformed payloads are permanent errors. Do not pin the poll offset.
    try:
        return _parse_event(update, secret)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _parse_event(update: dict[str, Any], secret: str) -> PressEvent | TextEvent | None:
    query = update.get("callback_query")
    if query:
        press = parse_callback(secret, query.get("data") or "")
        if press is None:
            return None
        message = query.get("message") or {}
        if type(message.get("message_id")) is not int or message["message_id"] <= 0:
            return None
        actor_id, actor_name = sender(query)
        return PressEvent(
            token=press.token,
            index=press.index,
            actor_id=actor_id,
            actor_name=actor_name,
            chat_id=(message.get("chat") or {}).get("id"),
            message_id=message.get("message_id"),
            callback_id=query.get("id"),
        )

    message = update.get("message")
    if not message:
        return None
    reply = message.get("reply_to_message") or {}
    text = message.get("text")
    if not reply or not isinstance(text, str):
        return None
    actor_id, actor_name = sender(message)
    return TextEvent(
        text=text,
        actor_id=actor_id,
        actor_name=actor_name,
        chat_id=(message.get("chat") or {}).get("id"),
        reply_to_message_id=reply.get("message_id"),
        message_id=message.get("message_id"),
    )


def message_location(update: dict[str, Any]) -> tuple[int | None, int | None]:
    """The chat and message a press happened in, for rewriting it afterwards."""
    query = update.get("callback_query") or {}
    message = query.get("message") or update.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    return (
        int(chat_id) if chat_id is not None else None,
        int(message_id) if message_id is not None else None,
    )


def callback_id(update: dict[str, Any]) -> str | None:
    query = update.get("callback_query") or {}
    value = query.get("id")
    return str(value) if value is not None else None
