"""In-memory transport for tests and local dry runs. No network, no token."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from ..core.models import Decision, Request
from .base import PressResult, Transport


@dataclass
class Sent:
    request: Request
    token: str
    text: str
    can_approve: bool


@dataclass
class FakeTransport(Transport):
    name: str = "fake"
    on_press: object = None
    sent: list[Sent] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    closed: list[tuple[str, str | None]] = field(default_factory=list)

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        self.sent.append(Sent(request, token, text, can_approve))

    def close(self, request: Request, decision: Decision, text: str) -> None:
        self.closed.append((request.id, decision.option))

    def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: object = None,
    ) -> None:
        self.texts.append(text)

    def run_forever(self, stop: threading.Event) -> None:  # pragma: no cover - nothing to poll
        stop.wait(0.05)

    # -- test helpers -------------------------------------------------------

    def last(self) -> Sent:
        if not self.sent:
            raise AssertionError("nothing was sent")
        return self.sent[-1]

    def press(
        self,
        option_id: str,
        actor_id: int = 111,
        chat_id: int | str | None = None,
        actor_name: str = "tester",
        request_id: str | None = None,
    ) -> PressResult:
        """Simulate a button press on the most recent (or a named) request."""
        sent = next((s for s in reversed(self.sent) if s.request.id == request_id), None) if request_id else self.last()
        if sent is None:
            raise AssertionError(f"no prompt for request {request_id}")
        index = next(i for i, o in enumerate(sent.request.options) if o.id == option_id)
        return self.on_press(  # type: ignore[misc]
            sent.token,
            index,
            actor_id,
            actor_name,
            chat_id if chat_id is not None else (sent.request.chat_id or 111),
        )
