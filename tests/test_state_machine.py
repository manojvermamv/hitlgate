"""The lifecycle: open -> resolved | expired | cancelled, and nothing after."""

from __future__ import annotations

import pytest

from hitlgate.core.models import Action, Status
from hitlgate.core.state import TransitionError, can, next_status


def test_resolve_from_open() -> None:
    assert next_status(Status.OPEN, Action.RESOLVE) is Status.RESOLVED


def test_expire_from_open() -> None:
    assert next_status(Status.OPEN, Action.EXPIRE) is Status.EXPIRED


def test_cancel_from_open() -> None:
    assert next_status(Status.OPEN, Action.CANCEL) is Status.CANCELLED


@pytest.mark.parametrize("terminal", [Status.RESOLVED, Status.EXPIRED, Status.CANCELLED])
@pytest.mark.parametrize("action", list(Action))
def test_terminal_states_never_move(terminal: Status, action: Action) -> None:
    assert not can(terminal, action)
    with pytest.raises(TransitionError):
        next_status(terminal, action)


def test_a_duplicate_press_cannot_re_resolve(settings) -> None:
    from hitlgate.core.models import Kind, Option, Request
    from hitlgate.core.models import Status as S
    from hitlgate.core.store import Store
    from hitlgate.core.tokens import token_hash

    store = Store(settings.db_path)
    request = Request(
        id="abc123",
        kind=Kind.APPROVAL,
        prompt="deploy",
        options=(Option("approve", "Approve"), Option("deny", "Deny")),
        created_at=1.0,
        expires_at=2.0,
        fingerprint="f",
    )
    store.create(request, token_hash("tok"))
    first = store.decide("abc123", "approve", actor_id=111, actor_name="me", at=1.1)
    assert first is not None and first.status is S.RESOLVED

    second = store.decide("abc123", "deny", actor_id=111, actor_name="me", at=1.2)
    assert second is None
    assert store.get("abc123").status is S.RESOLVED  # type: ignore[union-attr]
