"""Typed decisions, custom popups, confirm-to-press, and link buttons."""

from __future__ import annotations

import threading
import time

import pytest
from conftest import wait_until

from hitlgate.channels.base import Capabilities
from hitlgate.channels.fake import FakeChannel
from hitlgate.channels.telegram.render import build_keyboard
from hitlgate.core.audit import AuditLog
from hitlgate.core.handle import PressEvent, handle_press
from hitlgate.core.models import DENY, Decision, Kind, Option, Request, Status
from hitlgate.core.store import Store
from hitlgate.gateway import Gateway
from hitlgate.stores import MemoryStore


def build_gateway(settings, store=None):
    store = store or Store(settings.db_path)
    gateway = Gateway(settings, store, audit=AuditLog(settings.audit_path))
    channel = FakeChannel(store=store)
    channel.on_press = gateway.resolve
    channel.on_text = gateway.resolve_text
    gateway.transport = channel
    return gateway, channel


def _ask_in_thread(gateway, **kwargs):
    box: dict[str, Decision] = {}
    thread = threading.Thread(target=lambda: box.setdefault("d", gateway.ask(**kwargs)), daemon=True)
    thread.start()
    return thread, box


def _ask_text_in_thread(gateway, **kwargs):
    box: dict[str, Decision] = {}
    thread = threading.Thread(
        target=lambda: box.setdefault("d", gateway.ask_text(**kwargs)), daemon=True
    )
    thread.start()
    return thread, box


def test_ask_text_round_trip(settings) -> None:
    gateway, channel = build_gateway(settings)
    thread, box = _ask_text_in_thread(gateway, prompt="Which key should we rotate?")
    assert wait_until(lambda: bool(channel.sent))
    result = channel.reply("the one in staging")
    thread.join(5)

    decision = box["d"]
    assert decision.status is Status.RESOLVED
    assert decision.value == "the one in staging"
    assert decision.option is None
    assert result.chat_text and "recorded" in result.chat_text.lower()


def test_ask_text_uses_question_kind_and_no_buttons(settings) -> None:
    gateway, channel = build_gateway(settings)

    def run() -> None:
        gateway.ask_text("What is the incident id?", timeout=0.2)

    run()
    sent = channel.last()
    assert sent.request.kind is Kind.QUESTION
    assert sent.request.expects_text
    assert sent.request.options == ()
    assert sent.buttons == []
    assert "Reply to this message" in sent.text


def test_custom_popup_and_alert_reach_the_presser(settings) -> None:
    gateway, channel = build_gateway(settings)
    option = Option("approve", "Approve", popup="Deploying now", alert=True)
    thread, box = _ask_in_thread(gateway, prompt="Deploy?", options=(option, DENY))
    assert wait_until(lambda: bool(channel.sent))
    result = channel.press("approve")
    thread.join(5)

    assert result.toast == "Deploying now"
    assert result.alert is True
    assert box["d"].option == "approve"


def test_confirm_option_requires_a_second_press(settings) -> None:
    gateway, channel = build_gateway(settings)
    option = Option("delete", "Delete", confirm=True)
    thread, box = _ask_in_thread(gateway, prompt="Delete the table?", options=(option, DENY))
    assert wait_until(lambda: bool(channel.sent))

    first = channel.press("delete")
    assert not first.changed
    assert "again" in first.toast.lower()
    thread.join(0.2)
    assert thread.is_alive()

    second = channel.press("delete")
    thread.join(5)
    assert second.changed
    assert box["d"].option == "delete"


def test_option_value_becomes_the_decision_value(settings) -> None:
    gateway, channel = build_gateway(settings)
    options = (
        Option("eu", "EU", value={"region": "eu-west-1"}),
        Option("us", "US", value={"region": "us-east-1"}),
        DENY,
    )
    thread, box = _ask_in_thread(gateway, prompt="Pick a region", options=options)
    assert wait_until(lambda: bool(channel.sent))
    channel.press("us")
    thread.join(5)
    assert box["d"].value == {"region": "us-east-1"}


def test_link_option_is_a_url_button_not_a_callback(settings) -> None:
    request = Request(
        id="abc123",
        kind=Kind.APPROVAL,
        prompt="Review the diff",
        options=(Option("diff", "Open diff", url="https://example.com/diff"), DENY),
    )
    keyboard = build_keyboard(request, settings.secret, "tok", True)
    assert keyboard[0][0] == {"text": "Open diff", "url": "https://example.com/diff"}
    assert "callback_data" in keyboard[1][0]


def test_a_link_press_is_refused(settings) -> None:
    from hitlgate.core.tokens import new_token, token_hash

    store = Store(settings.db_path)
    token = new_token()
    request = Request(
        id="link1",
        kind=Kind.APPROVAL,
        prompt="Open",
        options=(Option("diff", "Diff", url="https://example.com"),),
        chat_id=111,
        created_at=time.time(),
        expires_at=time.time() + 60,
    )
    store.create(request, token_hash(token))
    result = handle_press(
        PressEvent(token, 0, 111, "tester", 111),
        store=store,
        settings=settings,
    )
    assert not result.changed
    assert "link" in result.toast.lower()


def test_channel_capabilities_shrink_the_approvable_budget(settings) -> None:
    gateway, channel = build_gateway(settings)
    channel.capabilities = Capabilities(max_text_length=300)
    decision = gateway.ask("A short prompt", timeout=0.2)
    assert decision.status is Status.EXPIRED
    assert channel.last().can_approve is False
    assert "too long" in channel.last().text.lower()


def test_gateway_runs_on_the_memory_store(settings) -> None:
    gateway, channel = build_gateway(settings, MemoryStore())
    thread, box = _ask_in_thread(gateway, prompt="Deploy?", timeout=5)
    assert wait_until(lambda: bool(channel.sent))
    channel.press("approve")
    thread.join(5)
    assert box["d"].status is Status.RESOLVED


def test_bad_input_type_is_rejected(settings) -> None:
    gateway, _ = build_gateway(settings)
    with pytest.raises(ValueError):
        gateway.ask("Answer", input_type="voice")


def test_send_message_chunks_long_text_and_buttons_the_last_part(settings) -> None:
    from fakes import RecordingApi

    from hitlgate.channels.telegram import TelegramChannel

    api = RecordingApi()
    channel = TelegramChannel(settings, Store(settings.db_path), api=api)
    channel.send_text(
        "A" * 9000,
        buttons=(Option("go", "Go", url="https://example.com/go"),),
    )

    assert len(api.messages) > 1
    assert api.messages[-1]["keyboard"][0][0]["text"] == "Go"
    assert all(message["keyboard"] is None for message in api.messages[:-1])


def test_send_photo_and_document_reach_the_channel(settings) -> None:
    gateway, channel = build_gateway(settings)
    buttons = (Option("ok", "OK"),)
    gateway.send_photo("https://example.com/shot.png", "the diff", buttons=buttons)
    gateway.send_document("/tmp/build.log", "full log", buttons=buttons)

    assert [row[0] for row in channel.media] == ["photo", "document"]
    assert channel.media[0][1] == "https://example.com/shot.png"
    assert channel.media[0][3] == 111
    assert channel.media[0][4][0].id == "ok"
    assert channel.media[1][2] == "full log"


def _alias_once(gateway, channel, method: str) -> Decision:
    box: dict[str, Decision] = {}
    baseline = len(channel.sent)

    def run() -> None:
        box["d"] = getattr(gateway, method)("Deploy?", timeout=5)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert wait_until(lambda: len(channel.sent) > baseline)
    channel.press("approve")
    thread.join(5)
    return box["d"]


def test_request_approval_and_ask_human_are_ask(settings) -> None:
    gateway, channel = build_gateway(settings)
    assert _alias_once(gateway, channel, "request_approval").status is Status.RESOLVED
    assert _alias_once(gateway, channel, "ask_human").status is Status.RESOLVED
