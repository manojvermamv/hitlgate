"""Channel contract. The core knows nothing about Telegram.

A channel renders a prompt, delivers it, rewrites it when the decision lands,
and (optionally) runs an inbound loop. Telegram is the first implementation; a
console or Slack channel is the same methods plus its own verification.

``Channel.capabilities`` is how the core avoids assuming Telegram's limits. The
gateway reads ``max_text_length`` before deciding whether a prompt is approvable.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from ..core.handle import PressResult
from ..core.models import Decision, Option, Request, Status
from ..core.store import StoreProtocol


@dataclass(frozen=True)
class Capabilities:
    """What the channel can do, so the core never assumes too much."""

    max_text_length: int = 4096
    max_buttons: int = 100
    callback_data_limit: int = 64
    can_edit_message: bool = True
    supports_text_reply: bool = True
    supports_url_buttons: bool = True
    max_file_size: int = 0  # Bytes. 0 means the channel cannot show files with a prompt.


@runtime_checkable
class Channel(Protocol):
    name: str
    capabilities: Capabilities

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        """Deliver ``request.files``, then the prompt with controls for ``request.options``."""

    def close(self, request: Request, decision: Decision, text: str) -> None:
        """Rewrite the delivered message now that it is decided."""

    def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        """Plain message, chunked to fit, optionally with link buttons."""

    def run_forever(self, stop: threading.Event) -> None:
        """Blocking inbound loop; returns when ``stop`` is set."""


@runtime_checkable
class InteractiveChannel(Channel, Protocol):
    """A channel that can parse its own updates and apply a handler result."""

    def parse_event(self, update: dict) -> object | None:
        """Turn one raw update into a press/text event, or None."""

    def apply(
        self,
        result: PressResult,
        *,
        callback_id: str | None = None,
        chat_id: int | str | None = None,
        message_id: int | None = None,
    ) -> None:
        """Show the toast, rewrite the message, send the reply."""


# Backwards-compatible names: earlier versions called this a Transport.
Transport = Channel


class ChannelError(Exception):
    """The channel could not deliver. The gateway fails loudly, not silently."""


class DeliveryUncertain(ChannelError):
    """A send may have reached the recipient even though confirmation was lost."""

    def __init__(self, message: str, request_id: str | None = None) -> None:
        self.request_id = request_id
        if request_id:
            message += f" Check with hitl get {request_id} before retrying."
        super().__init__(message)


TransportError = ChannelError


@dataclass
class Sent:
    """A prompt a fake or recording channel has delivered."""

    request: Request
    token: str
    text: str
    can_approve: bool
    buttons: list[list[Option]] = field(default_factory=list)


__all__ = [
    "Capabilities",
    "Channel",
    "ChannelError",
    "DeliveryUncertain",
    "InteractiveChannel",
    "PressResult",
    "Sent",
    "Transport",
    "TransportError",
]


def check_upload(store: StoreProtocol, request: Request) -> None:
    """Check before each file and once more before showing the controls."""
    if request.cancel_event is not None and request.cancel_event.is_set():
        raise ChannelError("the caller cancelled while files were being sent")
    current = store.get(request.id)
    if current is None or current.status is not Status.OPEN or time.time() >= current.expires_at:
        raise ChannelError("request closed before its files were delivered")
