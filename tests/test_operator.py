import json
from unittest.mock import patch

from fakes import RecordingApi

from hitlgate.channels.base import ChannelError
from hitlgate.channels.telegram import TelegramChannel, TelegramWebhook
from hitlgate.cli import main
from hitlgate.core.models import Status
from hitlgate.core.store import Store
from hitlgate.gateway import Gateway


def test_single_host_operator_flow(settings, capsys):
    api = RecordingApi()
    db = ["--db", str(settings.db_path), "--audit-log", str(settings.audit_path)]
    with patch("hitlgate.cli.build_settings", return_value=settings), patch(
        "hitlgate.channels.telegram.channel.BotApi", return_value=api
    ):
        assert main(db + ["ask", "Deploy payments 2.19 to production?", "--submit"]) == 0
    request_id = capsys.readouterr().out.strip()
    assert main(db + ["wait", request_id, "--timeout", "0"]) == 4
    feedback = capsys.readouterr()
    assert "still open" in feedback.err and f"hitl get {request_id}" in feedback.err
    assert main(db + ["pending"]) == 0
    assert "expires" in capsys.readouterr().out
    listener = TelegramChannel(settings, Store(settings.db_path), api=api)
    msg = api.messages[0]
    update = {"update_id": 42, "callback_query": {
        "id": "cb", "from": {"id": 111, "first_name": "Ada"},
        "message": {"chat": {"id": 111}, "message_id": 501},
        "data": msg["keyboard"][0][0]["callback_data"]}}
    assert TelegramWebhook(listener).handle(update)[0] == 200
    summary = api.edits[-1]["text"]
    assert "production" in summary and "Ada" in summary and request_id in summary
    assert "Execution unreported" in summary
    assert main(db + ["wait", request_id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["option"] == "approve"
    gateway = Gateway(settings, transport=listener)
    gateway.record_outcome(request_id, {"ok": False, "password": "marker"})
    assert "Execution failed" in api.edits[-1]["text"]
    assert "marker" not in api.edits[-1]["text"]
    assert main(db + ["get", request_id]) == 0
    out = capsys.readouterr().out
    assert "Execution failed" in out and "marker" not in out
    assert gateway.get(request_id).decision.approved


def test_outcome_edit_failure_does_not_undo_result(gateway):
    req = gateway.submit("Deploy?")
    gateway.transport.press("approve")
    with patch.object(gateway.transport, "close", side_effect=ChannelError("offline")) as close:
        gateway.record_outcome(req.id, {"ok": True})
    close.assert_called_once()
    assert gateway.get(req.id).outcome == {"ok": True}


def test_cli_delivery_error_has_actionable_exit(settings, capsys):
    with patch("hitlgate.cli.build_settings", return_value=settings), patch(
        "hitlgate.channels.telegram.channel.BotApi.send_message", side_effect=ChannelError("offline")
    ):
        assert main(["ask", "Run?", "--submit"]) == 1
    assert "offline" in capsys.readouterr().err
    assert not Store(settings.db_path).list_open()


def test_question_submission_uses_local_config_without_default_buttons(
        settings, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    for key in ("HITL_ALLOWED_USERS", "TELEGRAM_BOT_TOKEN", "HITL_DB"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env.local").write_text(
        f"HITL_ALLOWED_USERS=111\nTELEGRAM_BOT_TOKEN={settings.bot_token}\nHITL_DB={settings.db_path}\n")
    (tmp_path / ".env").write_text("HITL_ALLOWED_USERS=PLACEHOLDER\n")
    api = RecordingApi()
    with patch("hitlgate.channels.telegram.channel.BotApi", return_value=api):
        assert main(["ask", "Score", "--input", "rating", "--submit"]) == 0
    req = Store(settings.db_path).get(capsys.readouterr().out.strip())
    assert req.status == Status.OPEN and req.options == ()
    assert "1 to 5" in api.messages[0]["text"]
    assert api.messages[0]["force_reply"] is True


def test_cli_wait_diagnostics_do_not_pollute_json(settings, capsys):
    api = RecordingApi()
    with patch("hitlgate.cli.build_settings", return_value=settings), patch(
        "hitlgate.channels.telegram.channel.BotApi", return_value=api
    ):
        assert main(["ask", "Deploy?", "--timeout", "0.05", "--json"]) == 4
    out = capsys.readouterr()
    request_id = json.loads(out.out)["request_id"]
    assert f"hitl get {request_id}" in out.err and "expires" in out.err


def test_decorator_renders_positional_target_without_other_arguments():
    from unittest.mock import Mock
    from hitlgate import Decision, require_approval

    gate = Mock()
    gate.ask.return_value = Decision(Status.RESOLVED, option="approve")

    @require_approval(gate, "Deploy to {target}?")
    def deploy(target, password):
        return target

    assert deploy("staging", "private") == "staging"
    assert gate.ask.call_args.args[0] == "Deploy to staging?"
    assert "private" not in str(gate.ask.call_args)


def test_repeat_tap_shows_recorded_choice_and_request(gateway):
    req = gateway.submit("Deploy?")
    gateway.transport.press("deny")
    repeat = gateway.transport.press("approve")
    assert req.id in repeat.toast and "Denied" in repeat.toast
    assert not repeat.changed


def test_conflict_log_explains_one_listener(settings, caplog):
    from unittest.mock import Mock
    from hitlgate.channels.telegram.polling import poll_forever
    api = RecordingApi()
    api.get_updates = Mock(side_effect=ChannelError("409 Conflict"))
    channel = TelegramChannel(settings, Store(settings.db_path), api=api)
    stop = Mock()
    stop.is_set.side_effect = [False, True]
    poll_forever(channel, stop)
    assert "one listener" in caplog.text and "--submit" in caplog.text


def test_late_callback_edit_preserves_reported_outcome(settings):
    from test_update_handler import callback_update, make_store_request
    from hitlgate import handle_update

    api = RecordingApi()
    store = Store(settings.db_path)
    channel = TelegramChannel(settings, store, api=api)
    req, token = make_store_request(store)
    result = handle_update(callback_update(settings.secret, token, 0),
                           settings=settings, store=store)
    gateway = Gateway(settings, transport=channel)
    gateway.record_outcome(req.id, {"ok": True})
    channel.apply(result.press, callback_id="cb", chat_id=111, message_id=55)
    assert "Execution succeeded" in api.edits[-1]["text"]


def test_outcome_reported_while_edit_in_flight(settings):
    from test_update_handler import callback_update, make_store_request
    from hitlgate import handle_update

    api = RecordingApi()
    store = Store(settings.db_path)
    channel = TelegramChannel(settings, store, api=api)
    req, token = make_store_request(store)
    result = handle_update(callback_update(settings.secret, token, 0),
                           settings=settings, store=store)
    edit = api.edit_message_text

    def delayed_edit(chat_id, message_id, text):
        if "Execution unreported" in text:
            store.record_outcome(req.id, {"ok": False})
        return edit(chat_id, message_id, text)

    with patch.object(api, "edit_message_text", delayed_edit):
        channel.apply(result.press, callback_id="cb", chat_id=111, message_id=55)
    assert "Execution failed" in api.edits[-1]["text"]
