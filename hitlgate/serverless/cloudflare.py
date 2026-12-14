"""Cloudflare Workers adapter — design sketch, memory-backed.

Cloudflare's Python runtime (Pyodide) has no ``sqlite3`` and no unrestricted
sockets, so this adapter is only useful as a *front door*: verify and forward.
The real decision service should run where it can reach a durable store. The
JavaScript below is the recommended shape if you deploy at the edge:

    export default {
      async fetch(request, env) {
        if (request.method !== "POST") return new Response("method", {status: 405});
        const secret = request.headers.get("x-telegram-bot-api-secret-token");
        if (secret !== env.TELEGRAM_WEBHOOK_SECRET) return new Response("forbidden", {status: 403});
        const body = await request.text();
        const upstream = await fetch(env.HITL_ORIGIN + "/telegram/webhook", {
          method: "POST",
          headers: {
            "content-type": "application/json",
            "x-telegram-bot-api-secret-token": env.TELEGRAM_WEBHOOK_SECRET,
          },
          body,
        });
        return new Response(await upstream.text(), {status: upstream.status});
      },
    };

The Python helpers below let the same core, secret check and dedupe run inside a
Python-capable runtime (for example a Docker image on Workers Containers).
"""

from __future__ import annotations

import json
from typing import Any

from ..config import Settings
from ..stores import open_store
from .asgi import build_webhook


def create_handler(settings: Settings | None = None) -> Any:
    """A memory-backed webhook service for a single warm isolate.

    Decisions are lost when the isolate is recycled. Use it for a smoke test,
    not for approvals you must be able to audit later.
    """
    settings = settings or Settings.from_env()
    return build_webhook(settings, open_store(":memory:"))


def handle(method: str, headers: dict[str, str], body: bytes | str) -> tuple[int, str]:
    webhook = create_handler()
    if method.upper() != "POST":
        return 405, json.dumps({"error": "method not allowed"})
    status = webhook.check_secret({k.lower(): v for k, v in headers.items()})
    if status:
        return status, json.dumps(
            {"error": "missing secret token" if status == 401 else "forbidden"}
        )
    code, message = webhook.handle(body)
    return code, json.dumps({"ok": code == 200, "message": message})


__all__ = ["create_handler", "handle"]
