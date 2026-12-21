"""The one handler: a pressed button or a typed reply becomes a decision.

Both runners (long polling and webhook) feed the same functions, so the two
modes cannot drift. Nothing here knows how the event arrived.

Failures are answers, not exceptions: a stale token, a stranger's tap, a reply
to an expired prompt all return a ``PressResult`` the runner can show.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ..config import Settings
from .audit import AuditLog
from .models import Action, Decision, Status
from .render import render_closed
from .store import StoreProtocol
from .tokens import token_hash

MAX_TEXT_ANSWER = 2000


@dataclass(frozen=True)
class PressResult:
    """What to tell the human, and whether to rewrite the prompt message.

    ``changed`` is True only when this event moved the request out of ``open``.
    Runners use it to decide whether the message needs rewriting, which keeps a
    second press from editing (and re-delivering) an already closed prompt.
    ``request_id`` lets a caller wake that request's waiter without searching
    for it again.
    """

    toast: str = ""
    replace_text: str | None = None
    alert: bool = False
    chat_text: str | None = None
    changed: bool = False
    request_id: str | None = None


@dataclass(frozen=True)
class PressEvent:
    """A button press, already parsed from the channel's payload."""

    token: str
    index: int
    actor_id: int | None
    actor_name: str | None = None
    chat_id: int | None = None
    message_id: int | None = None
    callback_id: str | None = None


@dataclass(frozen=True)
class TextEvent:
    """A typed reply to a prompt, already matched to its message."""

    text: str
    actor_id: int | None
    actor_name: str | None = None
    chat_id: int | None = None
    reply_to_message_id: int | None = None
    message_id: int | None = None


def _result(request, toast: str = "", **kwargs: Any) -> PressResult:
    return PressResult(toast, request_id=getattr(request, "id", None), **kwargs)


def handle_press(
    event: PressEvent,
    *,
    store: StoreProtocol,
    settings: Settings,
    audit: AuditLog | None = None,
    clock=time.time,
) -> PressResult:
    now = clock()
    request = store.find_by_token(token_hash(event.token))
    if request is None:
        return PressResult("This request does not exist.", alert=True)

    if request.status is not Status.OPEN:
        if (request.decision and request.chat_id == event.chat_id
                and event.actor_id in settings.allowed_users
                and request.actor_id in (None, event.actor_id)):
            summary = render_closed(request, request.decision).splitlines()[0]
            return _result(request, f"Already recorded #{request.id} · {summary}"[:190], alert=True)
        return _result(request, f"Already {request.status.value}.", alert=True)

    if request.chat_id is not None and event.chat_id != request.chat_id:
        if audit:
            audit.write(request.id, "wrong_chat", actor_id=event.actor_id, chat_id=event.chat_id)
        return _result(request, "This request was sent to another chat.", alert=True)

    if (request.message_id is not None and event.message_id is not None
            and event.message_id != request.message_id):
        return _result(request, "This button belongs to a different message.", alert=True)

    if request.actor_id is not None and event.actor_id != request.actor_id:
        if audit:
            audit.write(request.id, "wrong_actor", actor_id=event.actor_id)
        return _result(request, "This request is assigned to someone else.", alert=True)

    if event.actor_id is None or event.actor_id not in settings.allowed_users:
        if audit:
            audit.write(request.id, "not_allowed", actor_id=event.actor_id)
        return _result(request, "You are not allowed to answer this.", alert=True)

    if now >= request.expires_at:
        expired = Decision(
            status=Status.EXPIRED, at=now, reason="timeout", request_id=request.id
        )
        closed = store.close(
            request.id, Action.EXPIRE, at=now, decision=expired, reason="timeout"
        )
        if closed is None:  # someone decided while we were expiring it
            current = store.get(request.id)
            return PressResult(
                f"Already {current.status.value}." if current else "Already answered.",
                request_id=request.id,
            )
        if audit:
            audit.write(request.id, "expired", reason="timeout")
        return _result(
            request,
            "This request has expired.",
            replace_text=render_closed(request, expired),
            alert=True,
            changed=True,
        )

    if not 0 <= event.index < len(request.options):
        return _result(request, "Unknown option.", alert=True)

    option = request.options[event.index]
    if option.is_link:
        return _result(request, "This button opens a link.", alert=True)

    if option.confirm and store.begin_confirm(
        request.id, event.actor_id, now, settings.confirm_window, option.id
    ):
        if audit:
            audit.write(request.id, "confirm_requested", actor_id=event.actor_id, option=option.id)
        return _result(request, f"Press “{option.label}” again to confirm.", alert=True)

    updated = store.decide(
        request.id,
        option.id,
        actor_id=event.actor_id,
        actor_name=event.actor_name,
        at=now,
        token_digest=token_hash(event.token),
    )
    if updated is None or updated.decision is None:
        current = store.get(request.id)
        return PressResult(
            f"Already {current.status.value}." if current else "Already answered.",
            render_closed(current, current.decision) if current else None,
            request_id=request.id,
        )

    if audit:
        audit.write(
            request.id,
            "pressed",
            option=option.id,
            actor_id=event.actor_id,
            actor_name=event.actor_name,
            chat_id=event.chat_id,
        )
    return _result(
        request,
        option.popup or f"Recorded: {option.label}",
        replace_text=render_closed(updated, updated.decision),
        alert=option.alert,
        changed=True,
    )


def handle_text(
    event: TextEvent,
    *,
    store: StoreProtocol,
    settings: Settings,
    audit: AuditLog | None = None,
    clock=time.time,
) -> PressResult:
    if not event.reply_to_message_id:
        return PressResult()
    request = store.find_by_message(event.chat_id, event.reply_to_message_id)
    if request is None:
        return PressResult()

    now = clock()
    if now >= request.expires_at:
        expired = Decision(
            status=Status.EXPIRED, at=now, reason="timeout", request_id=request.id
        )
        closed = store.close(
            request.id, Action.EXPIRE, at=now, decision=expired, reason="timeout"
        )
        if closed is None:  # raced with a real answer
            return PressResult("Already answered.", request_id=request.id)
        if audit:
            audit.write(request.id, "expired", reason="timeout")
        return _result(
            request,
            "This request has expired.",
            chat_text="This request has expired.",
            changed=True,
        )

    if request.actor_id is not None and event.actor_id != request.actor_id:
        if audit:
            audit.write(request.id, "wrong_actor", actor_id=event.actor_id)
        return _result(request, "This answer is for someone else.", alert=True)

    if event.actor_id is None or event.actor_id not in settings.allowed_users:
        if audit:
            audit.write(request.id, "not_allowed", actor_id=event.actor_id)
        return _result(request, "You are not allowed to answer this.", alert=True)

    text = (event.text or "").strip()
    if not text:
        return _result(request, "Empty answer; nothing was recorded.", alert=True)
    if len(text) > MAX_TEXT_ANSWER:
        return _result(
            request,
            f"Answer is {len(text)} characters; keep it under {MAX_TEXT_ANSWER}.",
            alert=True,
        )

    error = request.answer_error(text)
    if error:
        return _result(request, error, alert=True)

    updated = store.answer_text(
        request.id,
        text,
        actor_id=event.actor_id,
        actor_name=event.actor_name,
        at=now,
    )
    if updated is None or updated.decision is None:
        return _result(request, "Already answered.", chat_text="Already answered.")

    if audit:
        audit.write(
            request.id,
            "answered_text",
            actor_id=event.actor_id,
            actor_name=event.actor_name,
            chars=len(text),
        )
    return _result(
        request,
        "",
        chat_text=f"Answer recorded for #{request.id}.",
        changed=True,
    )


def press_handler(
    settings: Settings,
    store: StoreProtocol,
    audit: AuditLog | None = None,
    clock: Any = None,
) -> Any:
    """A five-argument press callback, for channels that do not build events."""
    kwargs: dict[str, Any] = {"store": store, "settings": settings, "audit": audit}
    if clock is not None:
        kwargs["clock"] = clock

    def on_press(
        token: str,
        index: int,
        actor_id: int | None,
        actor_name: str | None,
        chat_id: int | None,
    ) -> PressResult:
        return handle_press(
            PressEvent(token, index, actor_id, actor_name, chat_id), **kwargs
        )

    return on_press


def text_handler(
    settings: Settings,
    store: StoreProtocol,
    audit: AuditLog | None = None,
    clock: Any = None,
) -> Any:
    kwargs: dict[str, Any] = {"store": store, "settings": settings, "audit": audit}
    if clock is not None:
        kwargs["clock"] = clock

    def on_text(
        chat_id: int | None,
        reply_to_message_id: int | None,
        actor_id: int | None,
        actor_name: str | None,
        text: str,
    ) -> PressResult:
        return handle_text(
            TextEvent(text, actor_id, actor_name, chat_id, reply_to_message_id), **kwargs
        )

    return on_text
