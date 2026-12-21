"""End-to-end through the fake transport: press, wrong user, timeout, idempotency."""

from __future__ import annotations

import threading

import pytest
from conftest import wait_until

from hitlgate.config import ConfigError
from hitlgate.core.models import Decision, Status


def _ask_in_thread(gateway, **kwargs):
    box: dict[str, Decision] = {}

    def run() -> None:
        box["decision"] = gateway.ask(**kwargs)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_approve_press_resumes_the_caller(gateway) -> None:
    thread, box = _ask_in_thread(gateway, prompt="Deploy v2.18 to prod?", context={"diff": "+1 -1"})
    assert wait_until(lambda: bool(gateway.transport.sent))
    result = gateway.transport.press("approve")
    thread.join(5)

    decision = box["decision"]
    assert decision.status is Status.RESOLVED
    assert decision.option == "approve"
    assert decision.actor_id == 111
    assert decision.request_id == gateway.transport.last().request.id
    assert result.replace_text is not None
    assert "Approve" in result.replace_text


def test_deny_press(gateway) -> None:
    thread, box = _ask_in_thread(gateway, prompt="Delete the database?")
    assert wait_until(lambda: bool(gateway.transport.sent))
    gateway.transport.press("deny")
    thread.join(5)
    assert box["decision"].option == "deny"
    assert not box["decision"].approved


@pytest.mark.parametrize("options", [None, ["approve"], ["later", "skip"]])
def test_timeout_has_no_selection(gateway, options) -> None:
    decision = gateway.ask("Nobody will answer", options, timeout=0.05)
    assert decision.status is Status.EXPIRED
    assert decision.option is None
    assert not decision.approved
    assert decision.reason == "timeout"
    assert decision.request_id
    assert gateway.transport.closed  # the message was rewritten


def test_non_allowlisted_user_cannot_approve(gateway) -> None:
    thread, box = _ask_in_thread(gateway, prompt="Deploy?")
    assert wait_until(lambda: bool(gateway.transport.sent))
    result = gateway.transport.press("approve", actor_id=999, actor_name="stranger")
    assert "not allowed" in result.toast.lower()
    thread.join(0.2)
    assert thread.is_alive()  # still waiting for a real approver

    gateway.transport.press("approve", actor_id=111)
    thread.join(5)
    assert box["decision"].option == "approve"


def test_second_press_is_rejected(gateway) -> None:
    thread, _ = _ask_in_thread(gateway, prompt="Deploy?")
    assert wait_until(lambda: bool(gateway.transport.sent))
    first = gateway.transport.press("approve")
    second = gateway.transport.press("deny")
    thread.join(5)
    assert "Recorded" in first.toast
    assert "Already" in second.toast


def test_press_on_wrong_chat_is_rejected(gateway) -> None:
    thread, _ = _ask_in_thread(gateway, prompt="Deploy?")
    assert wait_until(lambda: bool(gateway.transport.sent))
    result = gateway.transport.press("approve", chat_id=999)
    assert "another chat" in result.toast
    thread.join(0.2)
    assert thread.is_alive()
    gateway.transport.press("approve")
    thread.join(5)


def test_assigned_request_only_accepts_that_person(gateway) -> None:
    gateways_settings = gateway.settings
    other = frozenset({111, 222})
    object.__setattr__(gateways_settings, "allowed_users", other)
    thread, _ = _ask_in_thread(gateway, prompt="Deploy?", actor_id=222)
    assert wait_until(lambda: bool(gateway.transport.sent))
    result = gateway.transport.press("approve", actor_id=111)
    assert "assigned" in result.toast
    thread.join(0.2)
    assert thread.is_alive()
    gateway.transport.press("approve", actor_id=222)
    thread.join(5)


def test_oversized_action_is_deny_only(gateway) -> None:
    huge = "line\n" * 2000
    thread, box = _ask_in_thread(gateway, prompt=huge, timeout=1.0)
    assert wait_until(lambda: bool(gateway.transport.sent))
    sent = gateway.transport.last()
    assert sent.can_approve is False
    assert "too long" in sent.text.lower()
    gateway.transport.press("deny")
    thread.join(5)
    assert box["decision"].option == "deny"


def test_timeout_press_is_refused(gateway) -> None:
    thread, _ = _ask_in_thread(gateway, prompt="Deploy?", timeout=0.2)
    assert wait_until(lambda: bool(gateway.transport.sent))
    thread.join(5)
    result = gateway.transport.press("approve")
    assert "expired" in result.toast.lower()


def test_idempotent_retry_reuses_the_request(gateway) -> None:
    thread, _ = _ask_in_thread(gateway, prompt="Pay invoice", timeout=1.0, idempotency_key="inv-7")
    assert wait_until(lambda: bool(gateway.transport.sent))
    gateway.transport.press("deny")
    thread.join(5)

    again = gateway.ask("Pay invoice", timeout=1.0, idempotency_key="inv-7")
    assert again.status is Status.RESOLVED
    assert again.option == "deny"
    assert len(gateway.transport.sent) == 1  # no second message


def test_cancel_wakes_the_waiter(gateway) -> None:
    thread, box = _ask_in_thread(gateway, prompt="Deploy?", timeout=5)
    assert wait_until(lambda: bool(gateway.transport.sent))
    request_id = gateway.transport.last().request.id
    gateway.cancel(request_id)
    thread.join(5)
    assert box["decision"].status is Status.CANCELLED


def test_audit_chain_is_intact_after_a_flow(gateway) -> None:
    thread, _ = _ask_in_thread(gateway, prompt="Deploy?")
    assert wait_until(lambda: bool(gateway.transport.sent))
    gateway.transport.press("approve")
    thread.join(5)
    assert gateway.verify_audit_chain()


def test_a_decision_from_another_process_is_seen(gateway) -> None:
    """The waiter must re-read the store, so a second process can resolve it."""
    thread, box = _ask_in_thread(gateway, prompt="Deploy?", timeout=5)
    assert wait_until(lambda: bool(gateway.transport.sent))
    request_id = gateway.transport.last().request.id

    # Simulate another process: no Event, no shared memory, just the row.
    gateway.store.decide(request_id, "approve", actor_id=111, actor_name="elsewhere", at=1.0)

    thread.join(3)
    assert not thread.is_alive()
    assert box["decision"].status is Status.RESOLVED
    assert box["decision"].actor_name == "elsewhere"


def test_empty_allowlist_refuses_to_ask(gateway) -> None:
    object.__setattr__(gateway.settings, "allowed_users", frozenset())
    with pytest.raises(ConfigError):
        gateway.ask("Deploy?")


def test_submit_returns_before_the_answer(gateway) -> None:
    request = gateway.submit("Deploy?", timeout=5)
    assert request.status is Status.OPEN
    assert len(gateway.transport.sent) == 1

    gateway.transport.press("approve")
    decision = gateway.wait_for(request.id, timeout=2)
    assert decision.status is Status.RESOLVED
    assert decision.option == "approve"


def test_wait_for_sees_a_decision_from_another_process(gateway) -> None:
    request = gateway.submit("Deploy?", timeout=5)
    gateway.store.decide(request.id, "deny", actor_id=111, actor_name="elsewhere", at=1.0)
    decision = gateway.wait_for(request.id, timeout=2)
    assert decision.status is Status.RESOLVED
    assert decision.option == "deny"


def test_submit_is_idempotent(gateway) -> None:
    first = gateway.submit("Pay invoice", idempotency_key="inv-9", timeout=5)
    second = gateway.submit("Pay invoice", idempotency_key="inv-9", timeout=5)
    assert first.id == second.id
    assert len(gateway.transport.sent) == 1


def test_async_aliases_start_the_listener(settings):
    import asyncio
    from unittest.mock import Mock
    from hitlgate import AsyncClient, FakeTransport

    async def check():
        for method in ("request_approval", "ask_human"):
            client = AsyncClient(settings, transport=FakeTransport())
            client._client.start = Mock()
            client._client.ask = Mock(return_value="decision")
            assert await getattr(client, method)("Deploy?", timeout=.01) == "decision"
            client._client.start.assert_called_once()
            await client.stop()

    asyncio.run(check())
