"""Store: idempotency, conditional transitions, event chain."""

from __future__ import annotations

import pytest

from hitlgate.core.models import Action, Kind, Option, Request, Status
from hitlgate.core.store import DuplicateRequest, Store, fingerprint_of
from hitlgate.core.tokens import token_hash


def make(store: Store, key: str | None = None, request_id: str = "r1") -> Request:
    options = (Option("approve", "Approve"), Option("deny", "Deny"))
    request = Request(
        id=request_id,
        kind=Kind.APPROVAL,
        prompt="deploy v2",
        options=options,
        source="test",
        idempotency_key=key,
        created_at=100.0,
        expires_at=200.0,
        fingerprint=fingerprint_of("deploy v2", options, {}),
    )
    return store.create(request, token_hash(f"tok-{request_id}"))


def test_idempotency_key_returns_the_first_request(settings) -> None:
    store = Store(settings.db_path)
    first = make(store, key="job-42", request_id="r1")
    with pytest.raises(DuplicateRequest) as caught:
        make(store, key="job-42", request_id="r2")
    assert caught.value.existing.id == first.id


def test_same_key_in_another_source_is_a_different_request(settings) -> None:
    store = Store(settings.db_path)
    make(store, key="k", request_id="r1")
    options = (Option("approve", "Approve"),)
    request = Request(
        id="r3",
        kind=Kind.APPROVAL,
        prompt="x",
        options=options,
        source="other",
        idempotency_key="k",
        created_at=1.0,
        expires_at=2.0,
        fingerprint=fingerprint_of("x", options, {}),
    )
    assert store.create(request, token_hash("t3")).id == "r3"


def test_decide_only_once(settings) -> None:
    store = Store(settings.db_path)
    make(store)
    assert store.decide("r1", "approve", actor_id=111, actor_name="me", at=100.5)
    assert store.decide("r1", "deny", actor_id=111, actor_name="me", at=100.6) is None


def test_unknown_option_is_refused(settings) -> None:
    store = Store(settings.db_path)
    make(store)
    assert store.decide("r1", "nope", actor_id=111, actor_name="me", at=100.5) is None
    assert store.get("r1").status is Status.OPEN  # type: ignore[union-attr]


def test_event_chain_verifies_and_detects_tampering(settings) -> None:
    store = Store(settings.db_path)
    make(store)
    store.decide("r1", "approve", actor_id=111, actor_name="me", at=100.5)
    assert store.verify_chain()
    assert len(store.events("r1")) >= 2

    # Rewrite one event's detail behind the chain's back.
    import sqlite3

    conn = sqlite3.connect(settings.db_path)
    conn.execute("UPDATE events SET detail = detail || 'x' WHERE seq = 1")
    conn.commit()
    conn.close()
    assert not store.verify_chain()


def test_expire_due_closes_open_requests(settings) -> None:
    store = Store(settings.db_path)
    make(store)
    assert store.expire_due(150.0) == []
    assert store.expire_due(201.0) == ["r1"]
    expired = store.get("r1")
    assert expired is not None and expired.status is Status.EXPIRED
    assert expired.decision is not None and expired.decision.request_id == "r1"


def test_cancel_then_decide_is_refused(settings) -> None:
    store = Store(settings.db_path)
    make(store)
    assert store.close("r1", Action.CANCEL, at=150.0)
    assert store.decide("r1", "approve", actor_id=111, actor_name="me", at=151.0) is None


def test_find_by_message_matches_any_typed_input(settings) -> None:
    store = Store(settings.db_path)
    options: tuple[Option, ...] = ()
    request = Request(
        id="typed1",
        kind=Kind.QUESTION,
        prompt="How many retries?",
        options=options,
        input_type="number",
        created_at=100.0,
        expires_at=200.0,
        fingerprint=fingerprint_of("How many retries?", options, {}),
    )
    store.create(request, token_hash("typed-token"))
    store.set_message_ref(request.id, 111, 700)

    found = store.find_by_message(111, 700)
    assert found is not None and found.id == request.id
    assert found.expects_text
    resolved = store.answer_text(
        request.id, "3", actor_id=111, actor_name="me", at=150.0
    )
    assert resolved is not None and resolved.decision.value == "3"
    assert store.find_by_message(111, 700) is None
