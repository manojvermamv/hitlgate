"""Telegram delivery policy, without network calls or real delays."""

from unittest.mock import Mock, patch

import httpx
import pytest

from hitlgate import BotApi, ChannelError, DeliveryUncertain, Gateway, Status, TelegramChannel
from hitlgate.cli import main


@pytest.fixture
def sleep(monkeypatch):
    delay = Mock()
    monkeypatch.setattr("hitlgate.channels.telegram.api.time.sleep", delay)
    return delay


def sent():
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError,
                                   httpx.WriteError, httpx.RemoteProtocolError])
def test_uncertain_prompt_is_not_resent(settings, sleep, error):
    client = Mock()
    client.post.side_effect = [error("lost reply"), sent()]
    gateway = Gateway(settings)
    gateway.transport = TelegramChannel(settings, gateway.store, api=BotApi(settings, client))
    with pytest.raises(DeliveryUncertain, match="Delivery uncertain") as caught:
        gateway.ask("Incident ID?", input_type="text", idempotency_key="incident", timeout=1)
    rid = caught.value.request_id
    assert rid and f"hitl get {rid}" in str(caught.value)
    assert gateway.get(rid).status is Status.CANCELLED
    assert gateway.get(rid).decision.reason == "delivery_uncertain"
    assert gateway.audit.read()[-1]["event"] == "delivery_uncertain"
    assert not gateway.ask("Incident ID?", input_type="text", idempotency_key="incident", timeout=1).approved
    client.post.assert_called_once()
    sleep.assert_not_called()


@pytest.mark.parametrize("failure", [
    httpx.ConnectTimeout("timeout"), httpx.ConnectError("dns"), httpx.PoolTimeout("pool"),
])
def test_pre_send_failure_can_retry(settings, sleep, failure):
    client = Mock()
    client.post.side_effect = [failure, sent()]
    assert BotApi(settings, client).send_message(111, "test") == 42
    sleep.assert_called_once_with(1)


@pytest.mark.parametrize("response", [
    httpx.Response(502), httpx.Response(408), httpx.Response(200, text="broken"),
    httpx.Response(200, json={"ok": True, "result": {}}),
])
def test_unconfirmed_response_is_uncertain(settings, sleep, response):
    client = Mock()
    client.post.return_value = response
    with pytest.raises(ChannelError, match="Delivery uncertain"):
        BotApi(settings, client).send_message(111, "test")
    client.post.assert_called_once()


@pytest.mark.parametrize("local", [True, False])
def test_media_is_not_replayed(settings, sleep, tmp_path, local):
    path = tmp_path / "sample.txt"
    path.write_text("test")
    client = Mock()
    client.post.side_effect = [httpx.ReadTimeout("lost"), sent()]
    with pytest.raises(ChannelError, match="Delivery uncertain"):
        BotApi(settings, client).send_document(111, str(path) if local else "https://example.org/doc")
    client.post.assert_called_once()


def test_rate_limit_and_bounded_retries(settings, sleep):
    client = Mock()
    api = BotApi(settings, client)
    client.post.side_effect = [httpx.Response(429, json={"parameters": {"retry_after": 7}}), sent()]
    assert api.send_message(111, "test") == 42
    sleep.assert_called_once_with(7)
    sleep.reset_mock()
    client.post.reset_mock()
    client.post.side_effect = httpx.ConnectTimeout("offline")
    with pytest.raises(ChannelError):
        api.send_message(111, "test")
    assert client.post.call_count == 3 and sleep.call_count == 2


def test_no_early_retry_for_long_rate_limit(settings, sleep):
    client = Mock()
    client.post.side_effect = [httpx.Response(429, json={"parameters": {"retry_after": 65}}), sent()]
    with pytest.raises(ChannelError, match="65"):
        BotApi(settings, client).send_message(111, "test")
    sleep.assert_not_called()


def test_auth_rejection_is_final_but_polling_can_retry(settings, sleep):
    client = Mock()
    api = BotApi(settings, client)
    client.post.return_value = httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
    with pytest.raises(ChannelError, match="Unauthorized"):
        api.send_message(111, "test")
    client.post.assert_called_once()
    client.post.side_effect = [httpx.ReadTimeout("poll"), httpx.Response(200, json={"ok": True, "result": []})]
    assert api.get_updates() == []
    sleep.assert_called_once_with(1)


def test_cli_uncertainty_has_id_and_no_success_output(settings, sleep, capsys):
    with patch("hitlgate.cli.build_settings", return_value=settings), patch(
        "httpx.Client.post", side_effect=httpx.ReadTimeout("lost")
    ) as post:
        assert main(["ask", "Deploy?", "--submit"]) == 1
    out = capsys.readouterr()
    assert not out.out and "Delivery uncertain" in out.err and "hitl get " in out.err
    post.assert_called_once()


@pytest.mark.parametrize("answered_early", [False, True])
def test_lost_response_and_button_press_order(settings, sleep, answered_early):
    import json

    from hitlgate import handle_update

    gateway = Gateway(settings)
    delivered = []

    def press():
        update = {"update_id": 87, "callback_query": {
            "id": "cb", "from": {"id": 111}, "message": {"chat": {"id": 111}, "message_id": 45},
            "data": delivered[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
        }}
        return handle_update(update, store=gateway.store, settings=settings)

    def receive(request):
        delivered.append(json.loads(request.content))
        if answered_early:
            assert press().decided
        raise httpx.ReadTimeout("response lost")

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        gateway.transport = TelegramChannel(settings, gateway.store, api=BotApi(settings, client))
        with pytest.raises(DeliveryUncertain) as caught:
            gateway.submit("Deploy?")
    assert len(delivered) == 1
    if not answered_early:
        assert not press().decided
    request = gateway.get(caught.value.request_id)
    assert request.decision.approved is answered_early
    assert request.status == (Status.RESOLVED if answered_early else Status.CANCELLED)


@pytest.mark.parametrize("kind", ["text", "number", "rating"])
@pytest.mark.parametrize("options", [None, []])
def test_telegram_opens_reply_for_typed_questions(settings, kind, options):
    client = Mock()
    client.post.return_value = sent()
    gateway = Gateway(settings)
    gateway.transport = TelegramChannel(settings, gateway.store, api=BotApi(settings, client))
    req = gateway.submit("Answer?", options=options, input_type=kind)
    payload = client.post.call_args.kwargs["json"]
    assert payload["reply_markup"] == {"force_reply": True}
    assert gateway.get(req.id).message_id == 42


def test_force_reply_preserves_inline_buttons_and_plain_messages(settings):
    client = Mock()
    client.post.return_value = sent()
    gateway = Gateway(settings)
    gateway.transport = TelegramChannel(settings, gateway.store, api=BotApi(settings, client))
    gateway.submit("Approve?")
    gateway.submit("Reply or skip", ["skip"], input_type="text")
    gateway.send_message("Notice")
    approval, mixed, plain = [call.kwargs["json"] for call in client.post.call_args_list]
    for payload in (approval, mixed):
        assert set(payload["reply_markup"]) == {"inline_keyboard"}
    assert "reply_markup" not in plain
