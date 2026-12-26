"""Transport contract (legacy name for a channel). The core knows nothing about Telegram.

A transport does three things: put a prompt in front of a human, take the buttons
away when it is over, and optionally run a loop that delivers presses back into
``Gateway.resolve``. Swapping transports changes no state logic.

New code should use ``hitlgate.channels``; this module stays so existing imports
keep working. ``PressResult`` is the same object in both places.
"""

from __future__ import annotations

import threading
from typing import Protocol, runtime_checkable

from ..core.handle import PressResult
from ..core.models import Decision, Request


@runtime_checkable
class Transport(Protocol):
    name: str

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        """Deliver the prompt with buttons for ``request.options``."""

    def close(self, request: Request, decision: Decision, text: str) -> None:
        """Rewrite the delivered message now that it is decided."""

    def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: object = None,
    ) -> None:
        """Plain message, chunked to fit. Link buttons are channel-specific."""

    def run_forever(self, stop: threading.Event) -> None:
        """Blocking inbound loop; returns when ``stop`` is set."""


class TransportError(Exception):
    """The transport could not deliver. The gateway fails loudly, not silently."""


__all__ = ["PressResult", "Transport", "TransportError"]
