"""Webhook security, dedupe, and the ASGI adapter."""

from __future__ import annotations

import asyncio
import json

import pytest
from fakes import RecordingApi
from test_update_handler import callback_update, make_store_request

from hitlgate.channels.base import ChannelError
from hitlgate.channels.telegram import TelegramChannel, TelegramWebhook
from hitlgate.channels.telegram.parse import SECRET_HEADER
from hitlgate.core.store import Store
from hitlgate.serverless.asgi import WEBHOOK_PATH, App


@pytest.fixture()
def channel(settings) -> TelegramChannel:
    return TelegramChannel(settings, Store(settings.db_path), api=RecordingApi())


@pytest.fixture()
def webhook(channel, settings) -> TelegramWebhook:
    return TelegramWebhook(channel, store=channel.store, settings=settings)


def test_secret_header_is_required_and_constant_time(webhook, settings) -> None:
    assert webhook.check_secret({}) == 401
    assert webhook.check_secret({SECRET_HEADER: "wrong"}) == 403
    assert webhook.check_secret({SECRET_HEADER: settings.webhook_secret}) == 0


def test_misconfigured_secret_refuses_everything(channel, settings) -> None:
    object.__setattr__(settings, "webhook_secret", "")
    webhook = TelegramWebhook(channel, store=channel.store, settings=settings)
    assert webhook.check_secret({SECRET_HEADER: ""}) == 403


def test_bad_json_is_a_400(webhook) -> None:
    assert webhook.handle(b"{not json")[0] == 400


def test_replayed_update_is_answered_200_but_not_reprocessed(webhook, channel, settings) -> None:
    request, token = make_store_request(channel.store)
    update = callback_update(settings.secret, token, 0, update_id=91)

    assert webhook.handle(update)[0] == 200
    edits_after_first = len(channel.api.edits)
    assert channel.store.get(request.id).decision.option == "approve"

    assert webhook.handle(update)[0] == 200
    assert len(channel.api.edits) == edits_after_first
    assert len(channel.api.answers) == 2
    assert channel.api.answers[-1]["text"] == "Already processed."


def test_webhook_requires_https_when_configuring(webhook) -> None:
    with pytest.raises(ChannelError):
        webhook.configure("http://example.com/telegram/webhook")


def test_configure_passes_the_secret(webhook, channel, settings) -> None:
    webhook.configure("https://bot.example.com/telegram/webhook", drop_pending=True)
    assert channel.api.webhooks == [
        {
            "url": "https://bot.example.com/telegram/webhook",
            "secret": settings.webhook_secret,
            "drop": True,
        }
    ]


def _call(app: App, *, method: str, path: str, headers: dict[str, str], body: bytes):
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    inbox = [{"type": "http.request", "body": body, "more_body": False}]
    sent: list[dict] = []

    async def receive():
        return inbox.pop(0) if inbox else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent[0]["status"], sent[-1]["body"]


def test_asgi_401_without_secret(channel, settings) -> None:
    app = App(TelegramWebhook(channel, store=channel.store, settings=settings))
    status, body = _call(app, method="POST", path=WEBHOOK_PATH, headers={}, body=b"{}")
    assert status == 401
    assert b"missing" in body


def test_asgi_403_with_wrong_secret(channel, settings) -> None:
    app = App(TelegramWebhook(channel, store=channel.store, settings=settings))
    status, _ = _call(
        app,
        method="POST",
        path=WEBHOOK_PATH,
        headers={SECRET_HEADER: "nope"},
        body=b"{}",
    )
    assert status == 403


def test_asgi_decides_a_real_update(channel) -> None:
    settings = channel.settings
    request, token = make_store_request(channel.store)
    app = App(TelegramWebhook(channel, store=channel.store, settings=settings))
    body = json.dumps(callback_update(settings.secret, token, 0)).encode()
    status, payload = _call(
        app,
        method="POST",
        path=WEBHOOK_PATH,
        headers={SECRET_HEADER: settings.webhook_secret},
        body=body,
    )
    assert status == 200
    assert json.loads(payload)["ok"] is True
    assert channel.store.get(request.id).decision.option == "approve"


def test_asgi_health_and_404(channel, settings) -> None:
    app = App(TelegramWebhook(channel, store=channel.store, settings=settings))
    status, _ = _call(app, method="GET", path="/health", headers={}, body=b"")
    assert status == 200
    status, _ = _call(app, method="GET", path="/nope", headers={}, body=b"")
    assert status == 404


def test_module_entrypoint_is_asgi3(webhook, monkeypatch):
    import inspect
    from hitlgate.serverless import asgi
    monkeypatch.setattr(asgi, "_app", App(webhook))
    assert inspect.iscoroutinefunction(asgi.app)
    assert _call(asgi.app, method="GET", path="/health", headers={}, body=b"")[0] == 200


def test_body_limit_rejects_instead_of_truncating(webhook, settings, monkeypatch):
    from hitlgate.serverless import asgi, vercel
    headers = {SECRET_HEADER: settings.webhook_secret}
    body = b"{}" + b" " * asgi.MAX_BODY
    monkeypatch.setattr(vercel, "_webhook", webhook)
    assert _call(App(webhook), method="POST", path=WEBHOOK_PATH, headers=headers, body=body)[0] == 413
    assert vercel.handle("POST", headers, body)[0] == 413


@pytest.mark.parametrize("length,auth,code", [("1", False, 401), ("bad", True, 400),
                                               ("-1", True, 400), ("1000001", True, 413)])
def test_vercel_checks_before_read(webhook, settings, monkeypatch, length, auth, code):
    from unittest.mock import Mock
    from hitlgate.serverless import vercel
    monkeypatch.setattr(vercel, "_webhook", webhook)
    handler = Mock(path=WEBHOOK_PATH, headers={"content-length": length})
    if auth:
        handler.headers[SECRET_HEADER] = settings.webhook_secret
    vercel.Handler.do_POST(handler)
    handler.rfile.read.assert_not_called()
    assert handler._send.call_args.args[0] == code


def test_asgi_chunk_limit(webhook, monkeypatch):
    from unittest.mock import AsyncMock
    from hitlgate.serverless import asgi
    monkeypatch.setattr(asgi, "MAX_BODY", 4)
    receive = AsyncMock(side_effect=[
        {"type": "http.request", "body": b"{}", "more_body": True},
        {"type": "http.request", "body": b"   ", "more_body": True},
    ])
    assert asyncio.run(asgi._read_body(receive)) is None
    assert receive.await_count == 2


@pytest.mark.parametrize("body, expected", [(b'{"update_id":1}', 200), (b"{}", 400)])
def test_vercel_authenticated_body(webhook, settings, monkeypatch, body, expected):
    from unittest.mock import Mock
    from hitlgate.serverless import vercel
    monkeypatch.setattr(vercel, "_webhook", webhook)
    headers = {"Content-Length": str(len(body)), SECRET_HEADER: settings.webhook_secret}
    handler = Mock(path=WEBHOOK_PATH, headers=headers)
    handler.rfile.read.return_value = body
    vercel.Handler.do_POST(handler)
    handler.rfile.read.assert_called_once_with(len(body))
    assert handler._send.call_args.args[0] == expected


def test_vercel_file_route_checks_secret_and_accepts_update(webhook, settings, monkeypatch):
    from unittest.mock import Mock
    from hitlgate.serverless import vercel

    monkeypatch.setattr(vercel, "_webhook", webhook)
    body = b'{"update_id":12}'
    headers = {SECRET_HEADER: settings.webhook_secret, "Content-Length": str(len(body))}
    assert vercel.handle("POST", {}, body, "/api/telegram")[0] == 401
    assert vercel.handle("POST", headers, body, "/api/telegram")[0] == 200
    handler = Mock(path="/api/telegram", headers=headers)
    handler.rfile.read.return_value = body
    vercel.Handler.do_POST(handler)
    assert handler._send.call_args.args[0] == 200
    assert vercel.handle("POST", headers, body, "/api/other")[0] == 404
