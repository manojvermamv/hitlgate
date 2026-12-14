"""ASGI app for a webhook deployment (uvicorn, Hypercorn, Lambda Web Adapter).

    hitl telegram mode webhook --url https://bot.example.com/telegram/webhook
    uvicorn hitlgate.serverless.asgi:app --host 0.0.0.0 --port 8080

Routes:
    POST /telegram/webhook   Telegram only, secret header required
    GET  /health             liveness, no secrets, no side effects
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..channels.telegram import TelegramChannel, TelegramWebhook
from ..config import Settings
from ..core.store import StoreProtocol
from ..stores import open_store

WEBHOOK_PATH = "/telegram/webhook"
HEALTH_PATH = "/health"
MAX_BODY = 1_000_000


def build_webhook(
    settings: Settings | None = None,
    store: StoreProtocol | None = None,
    channel: Any = None,
) -> TelegramWebhook:
    settings = settings or Settings.from_env()
    settings.require_telegram()
    store = store or open_store(settings.db_path)
    channel = channel or TelegramChannel(settings, store)
    return TelegramWebhook(channel, store=store, settings=settings)


class App:
    def __init__(self, webhook: TelegramWebhook) -> None:
        self.webhook = webhook

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()

        if path == HEALTH_PATH and method == "GET":
            await _respond(send, 200, {"ok": True})
            return
        if path != WEBHOOK_PATH:
            await _respond(send, 404, {"error": "not found"})
            return
        if method != "POST":
            await _respond(send, 405, {"error": "method not allowed"})
            return

        headers = scope.get("headers") or []
        status = self.webhook.check_secret(headers)
        if status == 401:
            await _respond(send, 401, {"error": "missing secret token"})
            return
        if status == 403:
            await _respond(send, 403, {"error": "forbidden"})
            return

        body = await _read_body(receive)
        code, message = await asyncio.to_thread(self.webhook.handle, body)
        await _respond(send, code, {"ok": code == 200, "message": message})


async def _read_body(receive: Any) -> bytes:
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        body += message.get("body", b"")
        if not message.get("more_body", False):
            break
        if len(body) > MAX_BODY:
            break
    return body[:MAX_BODY]


async def _respond(send: Any, status: int, payload: dict[str, Any]) -> None:
    body = json.dumps(payload).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def create_app(
    settings: Settings | None = None,
    store: StoreProtocol | None = None,
    channel: Any = None,
) -> App:
    return App(build_webhook(settings, store, channel))


# Module-level ASGI callable: ``uvicorn hitlgate.serverless.asgi:app``
# The app is built once and reused, so a worker keeps one store connection
# instead of opening a new SQLite handle on every request.
_app: App | None = None


def app(scope: dict, receive: Any, send: Any) -> Any:  # pragma: no cover - wiring
    global _app
    if _app is None:
        _app = create_app()
    return _app(scope, receive, send)


__all__ = ["WEBHOOK_PATH", "App", "app", "build_webhook", "create_app"]
