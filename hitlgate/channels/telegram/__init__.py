"""Telegram channel: the first implementation of ``hitlgate.channels.Channel``."""

from __future__ import annotations

from .api import BotApi
from .channel import TELEGRAM_CAPABILITIES, TelegramChannel
from .parse import parse_event
from .polling import poll_forever
from .webhook import TelegramWebhook

__all__ = [
    "TELEGRAM_CAPABILITIES",
    "BotApi",
    "TelegramChannel",
    "TelegramWebhook",
    "parse_event",
    "poll_forever",
]
