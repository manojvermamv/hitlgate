"""Vercel Python function adapter.

    api/telegram.py:
        from hitlgate.serverless.vercel import Handler

        class handler(Handler):  # noqa: N801 - Vercel looks for this name
            pass

Set ``HITL_DB=/tmp/hitl.sqlite``. ``/tmp`` is per-instance and ephemeral, so a
decision made by the webhook is not visible to a separate CLI process. For real
use, swap in a network store (see docs/SERVERLESS.md).
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from typing import Any

from .asgi import HEALTH_PATH, WEBHOOK_PATH, build_webhook

_webhook = None


def _service():
    global _webhook
    if _webhook is None:
        _webhook = build_webhook()
    return _webhook


def handle(
    method: str,
    headers: dict[str, str],
    body: bytes | str,
    path: str | None = None,
) -> tuple[int, str]:
    """Framework-free core, also usable from a test or another runtime."""
    webhook = _service()
    method = method.upper()
    clean = path.rstrip("/") if path else None
    if method == "GET":
        if clean is not None and clean != HEALTH_PATH.rstrip("/"):
            return 404, json.dumps({"error": "not found"})
        return 200, json.dumps({"ok": True})
    if clean is not None and clean != WEBHOOK_PATH.rstrip("/"):
        return 404, json.dumps({"error": "not found"})
    if method != "POST":
        return 405, json.dumps({"error": "method not allowed"})
    status = webhook.check_secret(headers)
    if status:
        return status, json.dumps(
            {"error": "missing secret token" if status == 401 else "forbidden"}
        )
    code, message = webhook.handle(body)
    return code, json.dumps({"ok": code == 200, "message": message})


class Handler(BaseHTTPRequestHandler):
    """Subclass as ``handler`` in ``api/telegram.py``."""

    def do_GET(self) -> None:
        if self.path.rstrip("/") != HEALTH_PATH:
            self._send(404, {"error": "not found"})
            return
        self._send(200, {"ok": True})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != WEBHOOK_PATH.rstrip("/"):
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        code, raw = handle(
            "POST",
            {k.lower(): v for k, v in self.headers.items()},
            body,
            path=self.path,
        )
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(raw.encode("utf-8"))

    def _send(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload)
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw.encode("utf-8"))

    def log_message(self, *_args: Any) -> None:  # keep tokens out of access logs
        return


__all__ = ["Handler", "handle"]
