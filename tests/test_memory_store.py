"""The memory store obeys the same contract as SQLite, including the races."""

from __future__ import annotations

import threading
import time

import pytest

from hitlgate.core.audit import AuditLog
from hitlgate.core.models import (
    APPROVE,
    DENY,
    Action,
    Kind,
    Request,
    Status,
    new_id,
)
from hitlgate.core.store import DuplicateRequest
from hitlgate.stores import MemoryStore, open_store


def make_request(**overrides) -> Request:
    now = time.time()
    base: dict = {
        "id": new_id(),
        "kind": Kind.APPROVAL,
        "prompt": "Deploy?",
        "options": (APPROVE, DENY),
        "chat_id": 111,
        "created_at": now,
        "expires_at": now + 60,
    }
    base.update(overrides)
    return Request(**base)


def test_open_store_factory_routes_by_target(settings) -> None:
    assert isinstance(open_store(":memory:"), MemoryStore)
    assert open_store(MemoryStore()).__class__ is MemoryStore
    path_store = open_store(settings.db_path)
    assert path_store.__class__.__name__ == "Store"


def test_create_is_unique_per_token_and_idempotency_key() -> None:
    store = MemoryStore()
    store.create(make_request(), "digest-1")
    with pytest.raises(DuplicateRequest):
        store.create(make_request(), "digest-1")

    store.create(make_request(source="ci", idempotency_key="run-7"), "digest-2")
    with pytest.raises(DuplicateRequest):
        store.create(make_request(source="ci", idempotency_key="run-7"), "digest-3")


def test_two_threads_cannot_both_decide() -> None:
    store = MemoryStore()
    request = make_request()
    store.create(request, None)
    wins: list[int] = []

    def press(actor: int) -> None:
        result = store.decide(
            request.id, "approve", actor_id=actor, actor_name=f"u{actor}", at=time.time()
        )
        if result is not None:
            wins.append(actor)

    threads = [threading.Thread(target=press, args=(n,)) for n in range(1, 9)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(wins) == 1
    stored = store.get(request.id)
    assert stored.status is Status.RESOLVED
    assert stored.decision.actor_id == wins[0]


def test_claim_update_is_first_writer_wins() -> None:
    store = MemoryStore()
    assert store.claim_update(42)
    assert not store.claim_update(42)
    assert store.claim_update(43)


def test_text_answer_and_find_by_message() -> None:
    store = MemoryStore()
    request = make_request(options=(), input_type="text")
    store.create(request, None)
    store.set_message_ref(request.id, 111, 500)

    found = store.find_by_message(111, 500)
    assert found is not None and found.id == request.id

    resolved = store.answer_text(
        request.id, "ship it", actor_id=111, actor_name="Ada", at=time.time()
    )
    assert resolved is not None and resolved.decision.value == "ship it"
    assert store.find_by_message(111, 500) is None  # no longer open


def test_expiry_closes_and_chains_events() -> None:
    store = MemoryStore()
    request = make_request(expires_at=time.time() - 1)
    store.create(request, None)
    assert store.expire_due(time.time()) == [request.id]
    stored = store.get(request.id)
    assert stored.status is Status.EXPIRED
    assert stored.decision.request_id == request.id
    assert store.verify_chain()
    assert [event["type"] for event in store.events(request.id)] == ["created", "expired"]


def test_cancel_and_outcome(settings) -> None:
    store = MemoryStore()
    request = make_request()
    store.create(request, None)
    closed = store.close(request.id, Action.CANCEL, at=time.time(), reason="operator")
    assert closed is not None and closed.status is Status.CANCELLED
    store.record_outcome(request.id, {"ok": True})
    assert store.get(request.id).outcome == {"ok": True}
    assert store.verify_chain()


def test_gateway_works_against_the_memory_store(settings) -> None:
    from hitlgate.channels.fake import FakeChannel
    from hitlgate.gateway import Gateway

    store = MemoryStore()
    gateway = Gateway(settings, store, audit=AuditLog(settings.audit_path))
    channel = FakeChannel(store=store)
    channel.on_press = gateway.resolve
    gateway.transport = channel

    box = {}
    thread = threading.Thread(
        target=lambda: box.setdefault("d", gateway.ask("Deploy?", timeout=3)), daemon=True
    )
    thread.start()
    deadline = time.time() + 3
    while not channel.sent and time.time() < deadline:
        time.sleep(0.01)
    channel.press("approve")
    thread.join(3)
    assert box["d"].status is Status.RESOLVED
