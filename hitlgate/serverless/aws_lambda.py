"""AWS Lambda handler for API Gateway HTTP API v2 / Function URL.

Warm containers reuse one webhook service, so the SQLite connection setup and
settings parsing happen once. Use ``/tmp`` for an isolated demo only. SQLite on
a network filesystem is unsupported. See docs/SERVERLESS.md for storage limits.

    # serverless.yml / SAM
    Handler: hitlgate.serverless.aws_lambda.handler
    Environment: TELEGRAM_BOT_TOKEN, HITL_ALLOWED_USERS, HITL_WEBHOOK_SECRET
"""

from __future__ import annotations

import base64
import json
from typing import Any

from .asgi import HEALTH_PATH, WEBHOOK_PATH, build_webhook, webhook_paths

_webhook = None


def _service():
    global _webhook
    if _webhook is None:
        _webhook = build_webhook()
    return _webhook


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload),
    }


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    webhook = _service()
    http = (event.get("requestContext") or {}).get("http") or {}
    method = (http.get("method") or event.get("httpMethod") or "POST").upper()
    path = event.get("rawPath") or event.get("path") or WEBHOOK_PATH
    on_webhook = path.rstrip("/").endswith(webhook_paths(webhook))
    on_health = path.rstrip("/").endswith(HEALTH_PATH)

    if method == "GET" and on_health:
        return _response(200, {"ok": True})
    if not on_webhook:
        return _response(404, {"error": "not found"})
    if method != "POST":
        return _response(405, {"error": "method not allowed"})

    status = webhook.check_secret(event.get("headers") or {})
    if status == 401:
        return _response(401, {"error": "missing secret token"})
    if status == 403:
        return _response(403, {"error": "forbidden"})

    body: bytes | str = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body)
    code, message = webhook.handle(body)
    return _response(code, {"ok": code == 200, "message": message})


__all__ = ["handler"]
