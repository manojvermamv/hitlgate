"""In-memory channel for tests, demos and local dry runs. No network, no token."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ..core.handle import PressResult
from ..core.models import Decision, Option, Request
from ..core.store import StoreProtocol
from .base import Capabilities, Channel, Sent


@dataclass
class FakeChannel(Channel):
    name: str = "fake"
    capabilities: Capabilities = field(default_factory=lambda: Capabilities(max_file_size=50_000_000))
    on_press: Any = None
    on_text: Any = None
    store: StoreProtocol | None = None
    sent: list[Sent] = field(default_factory=list)
    texts: list[tuple[str, int | None, list[Option] | None]] = field(default_factory=list)
    media: list[tuple[str, str, str, int | None, list[Option] | None]] = field(
        default_factory=list
    )
    closed: list[tuple[str, str | None]] = field(default_factory=list)
    _next_message_id: int = 1000

    # -- Channel protocol ---------------------------------------------------

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        rows: list[list[Option]] = [[]]
        if can_approve:
            rows = [[option] for option in request.options]
        elif request.options:
            deny = next((o for o in request.options if o.id == "deny"), request.options[-1])
            rows = [[deny]]
        # Record the message reference before announcing the send, so a test
        # that sees ``sent`` can immediately reply to it.
        if self.store is not None:
            self._next_message_id += 1
            self.store.set_message_ref(
                request.id, request.chat_id or 111, self._next_message_id
            )
        self.sent.append(Sent(request, token, text, can_approve, rows))

    def close(self, request: Request, decision: Decision, text: str) -> None:
        self.closed.append((request.id, decision.option))

    def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self.texts.append((text, chat_id, _flat(buttons)))

    def send_photo(
        self,
        photo: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self.media.append(("photo", photo, caption, chat_id, _flat(buttons)))

    def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self.media.append(("document", document, caption, chat_id, _flat(buttons)))

    def run_forever(self, stop: threading.Event) -> None:  # pragma: no cover - nothing to poll
        stop.wait(0.05)

    # -- test helpers -------------------------------------------------------

    def last(self) -> Sent:
        if not self.sent:
            raise AssertionError("nothing was sent")
        return self.sent[-1]

    def _target(self, request_id: str | None) -> Sent:
        sent = (
            next((s for s in reversed(self.sent) if s.request.id == request_id), None)
            if request_id
            else self.last()
        )
        if sent is None:
            raise AssertionError(f"no prompt for request {request_id}")
        return sent

    def press(
        self,
        option_id: str,
        actor_id: int = 111,
        chat_id: int | str | None = None,
        actor_name: str = "tester",
        request_id: str | None = None,
    ) -> PressResult:
        """Simulate a button press on the most recent (or a named) request."""
        sent = self._target(request_id)
        index = next(i for i, o in enumerate(sent.request.options) if o.id == option_id)
        return self.on_press(  # type: ignore[misc]
            sent.token,
            index,
            actor_id,
            actor_name,
            chat_id if chat_id is not None else (sent.request.chat_id or 111),
        )

    def reply(
        self,
        text: str,
        actor_id: int = 111,
        chat_id: int | str | None = None,
        actor_name: str = "tester",
        request_id: str | None = None,
    ) -> PressResult:
        """Simulate a typed reply to the prompt message."""
        sent = self._target(request_id)
        request = (
            self.store.get(sent.request.id) if self.store is not None else sent.request
        )
        if request is None or request.message_id is None:
            raise AssertionError("the prompt has no message_id to reply to")
        return self.on_text(  # type: ignore[misc]
            chat_id if chat_id is not None else (request.chat_id or 111),
            request.message_id,
            actor_id,
            actor_name,
            text,
        )


# Backwards-compatible name.
FakeTransport = FakeChannel


def _flat(
    buttons: Sequence[Option] | Sequence[Sequence[Option]] | None,
) -> list[Option] | None:
    if buttons is None:
        return None
    if buttons and isinstance(buttons[0], Option):
        return list(buttons)  # type: ignore[arg-type]
    return [option for row in buttons for option in row]  # type: ignore[union-attr]
