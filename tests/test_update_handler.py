"""One stored request, fed through both runners from recorded update shapes."""

from __future__ import annotations

import time

import pytest
from fakes import RecordingApi

from hitlgate.channels.telegram import TelegramChannel, TelegramWebhook
from hitlgate.channels.telegram.parse import parse_event
from hitlgate.core.handle import PressEvent, TextEvent
from hitlgate.core.models import APPROVE, DENY, Kind, Option, Request, Status, new_id
from hitlgate.core.store import Store
from hitlgate.core.tokens import callback_data, new_token, token_hash
from hitlgate.core.update import handle_update

NOW = 1_000.0


def make_store_request(
    store: Store,
    *,
    options=(APPROVE, DENY),
    input_type: str | None = None,
    chat_id: int = 111,
    message_id: int | None = 55,
    expires_at: float | None = None,
):
    created = time.time()
    request = Request(
        id=new_id(),
        kind=Kind.APPROVAL if input_type is None else Kind.QUESTION,
        prompt="Deploy v2.18?",
        options=tuple(options),
        chat_id=chat_id,
        created_at=created,
        expires_at=created + 60 if expires_at is None else expires_at,
        input_type=input_type,
    )
    token = new_token()
    store.create(request, token_hash(token))
    if message_id is not None:
        store.set_message_ref(request.id, chat_id, message_id)
    return request, token


def callback_update(secret: str, token: str, index: int, *, update_id: int = 10, user: int = 111):
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": user, "first_name": "Ada"},
            "message": {"message_id": 55, "chat": {"id": 111}},
            "data": callback_data(secret, token, index),
        },
    }


def reply_update(text: str, *, update_id: int = 11, user: int = 111):
    return {
        "update_id": update_id,
        "message": {
            "message_id": 77,
            "from": {"id": user, "first_name": "Ada"},
            "chat": {"id": 111},
            "text": text,
            "reply_to_message": {"message_id": 55},
        },
    }


@pytest.fixture()
def store(settings) -> Store:
    return Store(settings.db_path)


def test_parse_press_and_text_events(settings) -> None:
    press = parse_event(callback_update(settings.secret, "tok", 1), settings.secret)
    assert isinstance(press, PressEvent)
    assert press.index == 1
    assert press.actor_id == 111
    assert press.chat_id == 111

    text = parse_event(reply_update("ship it"), settings.secret)
    assert isinstance(text, TextEvent)
    assert text.text == "ship it"
    assert text.reply_to_message_id == 55


def test_parse_rejects_a_forged_callback(settings) -> None:
    update = callback_update(settings.secret, "tok", 1)
    update["callback_query"]["data"] = "hg1:tok:0:0000000000"
    assert parse_event(update, settings.secret) is None


def test_press_through_handle_update(settings, store) -> None:
    request, token = make_store_request(store)
    result = handle_update(
        callback_update(settings.secret, token, 0),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert result.action == "press"
    assert result.press.changed
    assert "Recorded" in result.press.toast
    assert result.press.replace_text and "Approve" in result.press.replace_text
    assert store.get(request.id).status is Status.RESOLVED

    replay = handle_update(
        callback_update(settings.secret, token, 0),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert replay.duplicate
    assert not replay.press.changed
    assert replay.press.replace_text is None
    assert replay.press.toast == "Already processed."


def test_typed_reply_through_handle_update(settings, store) -> None:
    request, _ = make_store_request(store, options=(), input_type="text")
    result = handle_update(
        reply_update("rotate the key, then redeploy"),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert result.action == "text"
    assert result.press.changed
    stored = store.get(request.id)
    assert stored.status is Status.RESOLVED
    assert stored.decision.value == "rotate the key, then redeploy"
    assert result.message_id is None  # never edit the human's own reply


def test_stranger_press_leaves_the_request_open(settings, store) -> None:
    request, token = make_store_request(store)
    result = handle_update(
        callback_update(settings.secret, token, 0, user=999),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert "not allowed" in result.press.toast.lower()
    assert store.get(request.id).status is Status.OPEN


def test_expired_press_is_closed_as_expired(settings, store) -> None:
    request, token = make_store_request(store, expires_at=NOW - 1)
    result = handle_update(
        callback_update(settings.secret, token, 0),
        store=store,
        settings=settings,
        clock=lambda: NOW,
    )
    assert result.press.changed
    assert "expired" in result.press.toast.lower()
    assert store.get(request.id).status is Status.EXPIRED


def test_polling_and_webhook_paths_agree(settings, tmp_path) -> None:
    """Same update, two runners, same stored decision and same visible edit."""
    poll_store = Store(tmp_path / "poll.sqlite")
    hook_store = Store(tmp_path / "hook.sqlite")

    poll_request, poll_token = make_store_request(poll_store)
    hook_request, hook_token = make_store_request(hook_store)

    api = RecordingApi()
    channel = TelegramChannel(settings, poll_store, api=api)
    channel.handle_raw(callback_update(settings.secret, poll_token, 1))
    assert poll_store.get(poll_request.id).decision.option == "deny"
    assert api.answers and api.edits

    api2 = RecordingApi()
    channel2 = TelegramChannel(settings, hook_store, api=api2)
    webhook = TelegramWebhook(channel2, store=hook_store, settings=settings)
    status, _ = webhook.handle(callback_update(settings.secret, hook_token, 1))
    assert status == 200
    assert hook_store.get(hook_request.id).decision.option == "deny"
    assert api2.answers[0]["text"] == api.answers[0]["text"]
    # The bodies differ only in the request id, which is unique by design.
    assert api2.edits[0]["text"].splitlines()[0] == api.edits[0]["text"].splitlines()[0]
    assert api2.edits[0]["message_id"] == api.edits[0]["message_id"] == 55


def test_custom_popup_and_value_option(settings, store) -> None:
    option = Option("eu", "EU", popup="Deploying to eu-west-1", alert=True, value={"region": "eu"})
    request, token = make_store_request(store, options=(option, DENY))
    result = handle_update(
        callback_update(settings.secret, token, 0),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert result.press.toast == "Deploying to eu-west-1"
    assert result.press.alert is True
    assert store.get(request.id).decision.value == {"region": "eu"}


def test_confirm_option_needs_two_presses(settings, store) -> None:
    option = Option("delete", "Delete", confirm=True)
    request, token = make_store_request(store, options=(option, DENY))

    first = handle_update(
        callback_update(settings.secret, token, 0, update_id=1),
        store=store,
        settings=settings,
        clock=lambda: NOW + 1,
    )
    assert not first.press.changed
    assert "again" in first.press.toast.lower()
    assert store.get(request.id).status is Status.OPEN

    second = handle_update(
        callback_update(settings.secret, token, 0, update_id=2),
        store=store,
        settings=settings,
        clock=lambda: NOW + 30,
    )
    assert second.press.changed
    assert store.get(request.id).decision.option == "delete"


@pytest.mark.parametrize("reply_id", [None, 99])
def test_unlinked_or_mismatched_text_leaves_question_open(settings, store, reply_id):
    request, _ = make_store_request(store, options=(), input_type="text")
    raw = reply_update("OK")
    if reply_id is None:
        del raw["message"]["reply_to_message"]
    else:
        raw["message"]["reply_to_message"]["message_id"] = reply_id
    assert not handle_update(raw, store=store, settings=settings).decided
    assert store.get(request.id).status is Status.OPEN
    assert handle_update(reply_update("OK", update_id=12), store=store, settings=settings).decided
    assert store.get(request.id).decision.value == "OK"


def test_legacy_replay_cannot_confirm_twice(settings, store):
    channel = TelegramChannel(settings, store, api=RecordingApi())
    req, token = make_store_request(store, options=(Option("approve", "Approve", confirm=True),))
    update = callback_update(settings.secret, token, 0)
    assert not channel.handle_raw(update).changed
    assert not channel.handle_raw(update).changed
    assert store.get(req.id).status is Status.OPEN
    assert channel.handle_raw(callback_update(settings.secret, token, 0, update_id=11)).changed
    assert store.get(req.id).decision.approved


@pytest.mark.parametrize("invalid", [None, True, -1, "10", 1.5, []])
def test_invalid_update_id_cannot_decide(settings, store, invalid):
    channel = TelegramChannel(settings, store, api=RecordingApi())
    req, token = make_store_request(store)
    update = callback_update(settings.secret, token, 0, update_id=invalid)
    if invalid is None:
        del update["update_id"]
    assert TelegramWebhook(channel).handle(update)[0] == 400
    assert channel.handle_raw(update) is None
    assert store.get(req.id).status is Status.OPEN
