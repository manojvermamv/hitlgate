"""``handle_update``: one pure function shared by polling and webhook runners.

It does three things, in order: dedupe the update, turn it into an event, and
run the state machine. It never touches the network; the runner carries out the
returned instructions (answer the callback, rewrite the message). That is what
lets both modes run the exact same code and be tested from recorded fixtures.
"""

from __future__ import annotations

import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from .audit import AuditLog
from .handle import PressEvent, PressResult, TextEvent, handle_press, handle_text
from .models import Status
from .store import StoreProtocol


class DeliveryPending(Exception):
    """Roll back the update claim so the runner can retry after sendMessage returns."""


@dataclass(frozen=True)
class UpdateResult:
    """What happened, plus what the channel should show."""

    action: str | None = None  # "press" | "text" | None
    press: PressResult = field(default_factory=PressResult)
    duplicate: bool = False
    ignored: bool = False
    callback_id: str | None = None
    chat_id: int | str | None = None
    message_id: int | None = None

    @property
    def handled(self) -> bool:
        # A duplicate callback has no action but still needs an answer.
        return self.action is not None or self.callback_id is not None

    @property
    def decided(self) -> bool:
        return self.press.changed


def _parse(update: dict[str, Any], settings: Settings, channel: Any):
    parser = getattr(channel, "parse_event", None) if channel is not None else None
    if parser is not None:
        return parser(update)
    from ..channels.telegram.parse import parse_event

    return parse_event(update, settings.secret)


def handle_update(
    raw_update: dict[str, Any],
    *,
    store: StoreProtocol,
    settings: Settings,
    audit: AuditLog | None = None,
    channel: Any = None,
    clock=time.time,
    dedupe: bool = True,
) -> UpdateResult:
    update_id = raw_update.get("update_id")
    claim = (store.processing_update(update_id)
             if dedupe and update_id is not None else nullcontext(True))
    with claim as fresh:
        if not fresh:
            # Still answer a replayed callback, or Telegram shows a spinner until it
            # times out. Parsing is pure, so recovering the callback id is safe; the
            # decision itself is not touched again.
            event = _parse(raw_update, settings, channel)
            if isinstance(event, PressEvent):
                return UpdateResult(
                    duplicate=True,
                    press=PressResult("Already processed.", changed=False),
                    callback_id=event.callback_id,
                    chat_id=event.chat_id,
                    message_id=event.message_id,
                )
            return UpdateResult(duplicate=True)

        event = _parse(raw_update, settings, channel)
        if event is None:
            return UpdateResult(ignored=True)

        if isinstance(event, PressEvent):
            press = handle_press(event, store=store, settings=settings, audit=audit, clock=clock)
            return UpdateResult(
                action="press",
                press=press,
                callback_id=event.callback_id,
                chat_id=event.chat_id,
                message_id=event.message_id,
            )

        if isinstance(event, TextEvent):
            press = handle_text(event, store=store, settings=settings, audit=audit, clock=clock)
            if (not press.request_id and event.reply_to_message_id and event.chat_id
                    and event.actor_id in settings.allowed_users):
                # A separate sender may still be waiting for Telegram's message ID.
                # Never infer the target. Only a later exact match can resolve it.
                now = clock()
                if any(r.expects_text and r.message_id is None and r.chat_id == event.chat_id
                       and r.actor_id in (None, event.actor_id)
                       and r.created_at <= now < min(r.created_at + 30, r.expires_at)
                       for r in store.list_open()):
                    raise DeliveryPending
            # Never edit the human's own reply; only the prompt message is ours.
            return UpdateResult(action="text", press=press, chat_id=event.chat_id)

        return UpdateResult(ignored=True)


__all__ = ["Status", "UpdateResult", "handle_update"]
