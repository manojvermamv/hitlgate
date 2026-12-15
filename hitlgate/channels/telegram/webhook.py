"""Webhook side: verify the secret, dedupe by ``update_id``, answer fast.

Telegram signs every request with ``X-Telegram-Bot-Api-Secret-Token``. That
header is checked in constant time *before* the body is parsed. Missing header
is 401, a wrong value is 403, and invalid JSON or update IDs return 400.
Persistence failures return 503. Committed updates return 200 even if feedback fails, so Telegram never retries a
message we have already seen.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from ...config import Settings
from ...core.audit import AuditLog
from ...core.store import StoreProtocol
from ...core.update import DeliveryPending, handle_update
from ..base import ChannelError
from .parse import SECRET_HEADER, constant_time_equals, telegram_update_id

log = logging.getLogger("hitlgate.telegram.webhook")
MAX_BODY = 1_000_000


def header_value(headers: Any, name: str) -> str | None:
    """Read one header from a dict, an httpx-style object, or ASGI byte pairs."""
    wanted = name.lower()

    def _text(value: Any) -> str:
        return value.decode("latin-1") if isinstance(value, (bytes, bytearray)) else str(value)

    if headers is None:
        return None
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if _text(key).lower() == wanted:
                return _text(value)
        return None
    if isinstance(headers, Sequence):
        for pair in headers:
            if (
                isinstance(pair, Sequence)
                and len(pair) == 2
                and _text(pair[0]).lower() == wanted
            ):
                return _text(pair[1])
    return None


class TelegramWebhook:
    def __init__(
        self,
        channel,
        *,
        store: StoreProtocol | None = None,
        settings: Settings | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self.channel = channel
        self.store = store or channel.store
        self.settings = settings or channel.settings
        self.audit = audit if audit is not None else getattr(channel, "audit", None)

    # -- security -----------------------------------------------------------

    def check_secret(self, headers: Any) -> int:
        """0 when the caller is Telegram, 401 when unsigned, 403 when wrong."""
        expected = self.settings.webhook_secret
        if not expected:
            # Refuse rather than accept unauthenticated input: a misconfigured
            # deployment must not become an open endpoint.
            log.error("HITL_WEBHOOK_SECRET is empty; refusing webhook calls")
            return 403
        provided = header_value(headers, SECRET_HEADER)
        if provided is None:
            return 401
        return 0 if constant_time_equals(provided, expected) else 403

    # -- processing ---------------------------------------------------------

    def handle(self, payload: bytes | str | dict[str, Any]) -> tuple[int, str]:
        if isinstance(payload, dict):
            update = payload
        else:
            if len(payload) > MAX_BODY or (isinstance(payload, str) and len(payload.encode()) > MAX_BODY):
                return 413, "body too large"
            try:
                update = json.loads(payload)
            except (ValueError, TypeError):
                return 400, "bad json"
        if telegram_update_id(update) is None:
            return 400, "bad update"

        try:
            result = handle_update(
                update,
                store=self.store,
                settings=self.settings,
                audit=self.audit,
                channel=self.channel,
            )
        except DeliveryPending:
            return 503, "prompt delivery pending"
        except Exception:
            log.exception("update not committed, requesting retry")
            return 503, "retry update"

        try:
            if result.handled:
                self.channel.apply(
                    result.press,
                    callback_id=result.callback_id,
                    chat_id=result.chat_id,
                    message_id=result.message_id,
                )
        except ChannelError as exc:
            log.warning("channel error while handling update: %s", exc)
        except Exception:
            log.exception("unexpected error while handling update")
        return 200, "ok"

    def configure(self, url: str | None = None, *, drop_pending: bool = False) -> str:
        target = url or self.settings.public_url
        if not target:
            raise ChannelError(
                "no webhook URL: pass --url or set HITL_PUBLIC_URL (it must be https://)"
            )
        return self.channel.use_webhook(target, drop_pending=drop_pending)


__all__ = ["TelegramWebhook", "header_value"]
