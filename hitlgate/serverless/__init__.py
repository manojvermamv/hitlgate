"""HTTP adapters. All of them wrap one ``TelegramWebhook``; none add logic."""

from __future__ import annotations

from .asgi import create_app

__all__ = ["create_app"]
