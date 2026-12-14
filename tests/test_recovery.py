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
