"""Channels. Telegram is first; the interface is not Telegram-shaped."""

from __future__ import annotations

from .base import (
    Capabilities,
    Channel,
    ChannelError,
    InteractiveChannel,
    PressResult,
    Sent,
    TransportError,
)
from .fake import FakeChannel, FakeTransport

__all__ = [
    "Capabilities",
    "Channel",
    "ChannelError",
    "FakeChannel",
    "FakeTransport",
    "InteractiveChannel",
    "PressResult",
    "Sent",
    "TransportError",
]
