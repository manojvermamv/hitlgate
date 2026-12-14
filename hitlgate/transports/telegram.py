"""Compatibility shim for the old ``Transports`` name.

New code imports ``hitlgate.channels.telegram.TelegramChannel``. The constructor
order here matches the pre-channel API (``on_press`` before ``store``).
"""

from __future__ import annotations

from typing import Any

import httpx

from ..channels.telegram import BotApi, TelegramChannel
from ..config import Settings
from ..core.store import StoreProtocol


class TelegramTransport(TelegramChannel):
    def __init__(
        self,
        settings: Settings,
        on_press: Any,
        store: StoreProtocol,
        client: httpx.Client | None = None,
    ) -> None:
        api = BotApi(settings, client) if client is not None else None
        super().__init__(settings, store, api=api, on_press=on_press)


__all__ = ["BotApi", "TelegramChannel", "TelegramTransport"]
