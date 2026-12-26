from unittest.mock import Mock, patch

import pytest
from fakes import RecordingApi
from test_update_handler import callback_update, make_store_request

from hitlgate.channels.telegram import TelegramChannel, TelegramWebhook
from hitlgate.channels.telegram.polling import OFFSET_KEY, poll_forever
from hitlgate.core.models import Decision, Status
from hitlgate.core.store import Store
from hitlgate.decorators import require_approval


@pytest.mark.parametrize("join", [False, True])
def test_short_wait_leaves_request_answerable(gateway, join):
    req = gateway.submit("Deploy?", timeout=300, idempotency_key="job")
    result = (gateway.ask("Deploy?", idempotency_key="job", timeout=.01)
              if join else gateway.wait_for(req.id, timeout=.01))
    assert result.status == Status.OPEN and result.reason == "wait_timeout"
    assert not result.approved and not gateway.transport.closed
    gateway.transport.press("approve")
    assert gateway.wait_for(req.id).approved


@pytest.mark.parametrize("kind,bad,good", [
    ("number", "banana", "0"), ("number", "inf", "-0.25"),
    ("number", "NaN", "2.5"), ("rating", "6", "5"), ("rating", "1.5", "1"),
])
def test_bad_input_can_be_corrected(gateway, kind, bad, good):
    req = gateway.submit("Score?", input_type=kind)
    gateway.store.set_message_ref(req.id, 111, 42)
    result = gateway.resolve_text(111, 42, 111, "Ada", bad)
    assert not result.changed and "reply" in result.toast.lower()
    assert gateway.get(req.id).status == Status.OPEN
    gateway.resolve_text(111, 42, 111, "Ada", good)
    assert gateway.get(req.id).decision.value == good


def test_mask_nested_fields_and_avoid_argument_capture(gateway):
    gateway.submit("Review", context={"db": [{"Password": "marker", "access_token": "marker"}]})
    assert "marker" not in gateway.transport.last().text
    gateway.audit.write("x", "test", api_key="marker")
    assert "marker" not in gateway.settings.audit_path.read_text()
    gate = Mock()
    gate.ask.return_value = Decision(Status.RESOLVED, option="approve")

    @require_approval(gate, "Run?")
    def operation(value, password):
        return value
    assert operation("private", password="marker") == "private"
    assert gate.ask.call_args.kwargs["context"] == {"function": "operation"}


def test_event_failure_rolls_back_decision(gateway):
    req = gateway.submit("Deploy?")
    with patch.object(gateway.store, "_event", side_effect=OSError("disk")):
        with pytest.raises(OSError):
            gateway.transport.press("approve")
    assert gateway.get(req.id).status == Status.OPEN
    assert gateway.transport.press("approve").changed


@pytest.mark.parametrize("field", ["actor_id", "at"])
def test_verify_event_metadata(gateway, field):
    req = gateway.submit("Deploy?")
    gateway.transport.press("approve")
    assert gateway.store.verify_chain()
    with gateway.store._connection() as conn:
        conn.execute(f"UPDATE events SET {field}=999 WHERE request_id=?", (req.id,))
    assert not gateway.store.verify_chain()


def test_webhook_retries_only_before_commit(settings):
    store = Store(settings.db_path)
    channel = TelegramChannel(settings, store, api=RecordingApi())
    hook = TelegramWebhook(channel)
    req, token = make_store_request(store)
    update = callback_update(settings.secret, token, 0)
    with patch.object(store, "decide", side_effect=OSError("disk")):
        assert hook.handle(update)[0] == 503
    assert store.get(req.id).status == Status.OPEN
    with patch.object(channel, "apply", side_effect=OSError("offline")):
        assert hook.handle(update)[0] == 200
    assert store.get(req.id).decision.approved
    assert hook.handle(update)[0] == 200
    assert len(store.events(req.id)) == 2


def test_poll_retries_failed_update_before_advancing(settings):
    store = Store(settings.db_path)
    api = RecordingApi()
    channel = TelegramChannel(settings, store, api=api)
    req, token = make_store_request(store)
    update = callback_update(settings.secret, token, 0)
    stop = Mock()
    stop.is_set.side_effect = [False, False, True]
    api.get_updates = Mock(return_value=[update])
    original = store.decide
    attempts = []

    def transient(*args, **kwargs):
        attempts.append(store.get_meta(OFFSET_KEY))
        if len(attempts) == 1:
            raise OSError("disk")
        return original(*args, **kwargs)

    with patch.object(store, "decide", transient):
        poll_forever(channel, stop)
    assert attempts == [None, None]
    assert store.get(req.id).decision.approved
    assert store.get_meta(OFFSET_KEY) == "11"


def test_malformed_callback_does_not_block_later_updates(settings):
    store = Store(settings.db_path)
    channel = TelegramChannel(settings, store, api=RecordingApi())
    hook = TelegramWebhook(channel)
    assert hook.handle({"update_id": 1, "callback_query": {"data": 123}})[0] == 200
    req, token = make_store_request(store)
    assert hook.handle(callback_update(settings.secret, token, 0))[0] == 200
    assert store.get(req.id).decision.approved


def test_legacy_schema_and_events_still_open(settings):
    import hashlib
    import sqlite3

    from hitlgate.core.store import SCHEMA
    legacy = SCHEMA.replace("    confirm_option TEXT,\n", "")
    body = '{"d": {"status": "open"}, "r": "legacy", "t": "created"}'
    with sqlite3.connect(settings.db_path) as conn:
        conn.executescript(legacy)
        conn.execute("INSERT INTO events(request_id,at,type,detail,hash) VALUES(?,?,?,?,?)",
                     ("legacy", 1, "created", body, hashlib.sha256(body.encode()).hexdigest()))
    store = Store(settings.db_path)
    req, _ = make_store_request(store)
    assert store.begin_confirm(req.id, 111, 100, 30, "approve")
    assert store.get(req.id).confirm_option == "approve"
    assert store.verify_chain()


@pytest.mark.parametrize("timeout", [float("inf"), float("nan")])
def test_invalid_timeout_never_creates_request(gateway, timeout):
    with pytest.raises(ValueError, match="timeout"):
        gateway.submit("Run?", timeout=timeout)
    assert not gateway.pending()


def test_missing_chat_does_not_confirm_bound_request(gateway):
    req = gateway.submit("Run?")
    result = gateway.resolve(gateway.transport.last().token, 0, 111, "Ada", None)
    assert not result.changed and gateway.get(req.id).status == Status.OPEN


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("wrong", ["chat", "message", "actor", "missing"])
def test_unbound_press_cannot_decide_or_edit(settings, expired, wrong):
    store = Store(settings.db_path)
    api = RecordingApi()
    channel = TelegramChannel(settings, store, api=api)
    req, token = make_store_request(store, expires_at=1 if expired else None)
    update = callback_update(settings.secret, token, 0, user=999 if wrong == "actor" else 111)
    msg = update["callback_query"]["message"]
    if wrong == "chat":
        msg["chat"]["id"] = 222
    elif wrong == "message":
        msg["message_id"] = 777
    elif wrong == "missing":
        del msg["message_id"]
    assert TelegramWebhook(channel).handle(update)[0] == 200
    channel.handle_raw(update)
    assert store.get(req.id).status == Status.OPEN
    assert not api.edits


def test_fast_reply_retried_only_until_delivery_finishes(settings):
    from test_update_handler import reply_update

    store = Store(settings.db_path)
    hook = TelegramWebhook(TelegramChannel(settings, store, api=RecordingApi()))
    req, _ = make_store_request(store, options=(), input_type="text", message_id=None)
    raw = reply_update("OK")
    assert hook.handle(raw)[0] == 503
    assert hook.handle(reply_update("no", update_id=12, user=999))[0] == 200
    Store(settings.db_path).set_message_ref(req.id, 111, 55)
    assert hook.handle(raw)[0] == 200
    assert store.get(req.id).decision.value == "OK"


def test_delivery_retry_has_deadline(settings):
    from test_update_handler import reply_update
    from hitlgate import handle_update
    store = Store(settings.db_path)
    req, _ = make_store_request(store, options=(), input_type="text", message_id=None)
    result = handle_update(reply_update("OK"), store=store, settings=settings,
                           clock=lambda: req.created_at + 45)
    assert not result.decided


def test_polling_forgets_idle_offset_across_restart_and_while_running(settings):
    store = Store(settings.db_path)
    api = RecordingApi()
    channel = TelegramChannel(settings, store, api=api)
    now = [1_700_000_000]
    seen = []

    def receive(offset, timeout):
        seen.append(offset)
        if len(seen) in (2, 4):
            now[0] += 8 * 86400
        return [{"update_id": {1: 900, 3: 20}[len(seen)]}] if len(seen) in (1, 3) else []

    api.get_updates = receive
    store.set_meta(OFFSET_KEY, "9999")  # old installation, timestamp unknown
    with patch("hitlgate.channels.telegram.polling.time", create=True) as clock:
        clock.time.side_effect = lambda: now[0]
        for count in (2, 3):
            stop = Mock()
            stop.is_set.side_effect = [False] * count + [True]
            poll_forever(channel, stop)
    assert seen == [None, 901, None, 21, None]


def test_poll_retries_fast_answer_before_acknowledging_batch(settings):
    from test_update_handler import reply_update
    store = Store(settings.db_path)
    api = RecordingApi()
    req, _ = make_store_request(store, options=(), input_type="text", message_id=None)
    batch = [reply_update("OK"), {"update_id": 12}]
    api.get_updates = Mock(return_value=batch)
    stop = Mock()
    stop.is_set.side_effect = [False, False, True]

    def finish_delivery(_delay):
        assert store.get_meta(OFFSET_KEY) is None
        Store(settings.db_path).set_message_ref(req.id, 111, 55)

    stop.wait.side_effect = finish_delivery
    poll_forever(TelegramChannel(settings, store, api=api), stop)
    assert store.get(req.id).decision.value == "OK"
    assert store.get_meta(OFFSET_KEY) == "13"


def test_channel_never_edits_an_unrelated_message(settings):
    from hitlgate import handle_update
    store = Store(settings.db_path)
    api = RecordingApi()
    channel = TelegramChannel(settings, store, api=api)
    req, token = make_store_request(store)
    result = handle_update(callback_update(settings.secret, token, 0), store=store, settings=settings)
    assert store.get(req.id).decision.approved
    channel.apply(result.press, callback_id="cb", chat_id=111, message_id=999)
    assert not api.edits


def test_poll_skips_missing_update_id_before_valid_press(settings):
    store = Store(settings.db_path)
    api = RecordingApi()
    req, token = make_store_request(store)
    invalid = callback_update(settings.secret, token, 0)
    del invalid["update_id"]
    api.get_updates = Mock(return_value=[invalid, callback_update(settings.secret, token, 1)])
    stop = Mock()
    stop.is_set.side_effect = [False, True]
    poll_forever(TelegramChannel(settings, store, api=api), stop)
    assert store.get(req.id).decision.option == "deny"
    assert store.get_meta(OFFSET_KEY) == "11"


def test_sqlite_bot_binding_and_rotation(settings):
    from dataclasses import replace
    from hitlgate import ConfigError

    store = Store(settings.db_path)
    store.set_meta(OFFSET_KEY, "900001")
    TelegramChannel(settings, store, api=RecordingApi())
    assert not store.get_meta(OFFSET_KEY)
    store.set_meta(OFFSET_KEY, "501")
    bot_id = settings.bot_token.partition(":")[0]
    rotated = replace(settings, bot_token=bot_id + ":" + "x" * 35)
    TelegramChannel(rotated, Store(settings.db_path), api=RecordingApi())
    other = replace(settings, bot_token="654321:" + "x" * 35)
    with pytest.raises(ConfigError, match="different Telegram bot"):
        TelegramChannel(other, Store(settings.db_path), api=RecordingApi())
    assert store.get_meta(OFFSET_KEY) == "501"


def test_async_decorator_offloads_only_approval():
    import asyncio
    import threading
    from hitlgate import ApprovalDenied

    async def run():
        loop_thread = threading.get_ident()
        calls = []

        def ask(*args, **kwargs):
            assert threading.get_ident() != loop_thread
            return Decision(Status.RESOLVED, option=choice)

        @require_approval(Mock(ask=ask), "Deploy {target}?")
        async def deploy(target="test"):
            calls.append(threading.get_ident())
            return target

        choice = "deny"
        with pytest.raises(ApprovalDenied):
            await deploy()
        choice = "approve"
        assert await deploy() == "test"
        assert calls == [loop_thread]

    asyncio.run(run())


def test_listener_metadata_error_reaches_caller(settings):
    import sqlite3
    from hitlgate import Client

    client = Client(settings, start=False)
    try:
        with patch.object(client.store, "get_meta", side_effect=sqlite3.OperationalError("locked")):
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                client.start()
        assert not client._threads
    finally:
        client.stop()


def test_standalone_ask_limits_poll_timeout(settings):
    from hitlgate.cli import _ask, _parser

    with patch("hitlgate.cli.Client") as factory:
        client = factory.return_value
        client.submit.return_value.status = Status.OPEN
        client.wait_for.return_value = Decision(Status.RESOLVED, option="approve")
        with patch("hitlgate.cli._waiting"):
            assert _ask(_parser().parse_args(["ask", "Approve?"]), settings) == 0
        assert factory.call_args.args[0].poll_timeout == 1
        assert settings.poll_timeout == 25


def test_late_reply_gets_one_notification(settings):
    from test_update_handler import reply_update

    store = Store(settings.db_path)
    api = RecordingApi()
    make_store_request(store, input_type="text", options=(), expires_at=1)
    hook = TelegramWebhook(TelegramChannel(settings, store, api=api))
    assert hook.handle(reply_update("late"))[0] == 200
    assert [m["text"] for m in api.messages] == ["This request has expired."]


def test_stopped_clients_reject_reuse_without_sending(settings):
    import asyncio
    from hitlgate import AsyncClient, Client

    client = Client(settings, start=False)
    client.stop()
    client.stop()
    with pytest.raises(RuntimeError, match="closed"):
        client.submit("Deploy?")
    assert not client.pending()

    async def run():
        client = AsyncClient(settings)
        with patch.object(client._client.transport.api, "get_updates", return_value=[]):
            await client.start()
            await client.stop()
            with pytest.raises(RuntimeError, match="closed"):
                await client.ask("Deploy?")
            with pytest.raises(RuntimeError, match="closed"):
                await client.start()

    asyncio.run(run())
