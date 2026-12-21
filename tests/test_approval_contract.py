from argparse import Namespace
from unittest.mock import Mock

import pytest

from hitlgate.channels.telegram.render import build_keyboard
from hitlgate.cli import _report
from hitlgate.core.memory_store import MemoryStore
from hitlgate.core.models import Decision, Option, Status
from hitlgate.decorators import ApprovalDenied, require_approval


@pytest.mark.parametrize("choice", ["reject", "skip", "cancel", "later", "deny"])
def test_custom_choice_never_authorizes(choice):
    decision = Decision(Status.RESOLVED, option=choice)
    gateway = Mock()
    gateway.ask.return_value = decision
    action = Mock()
    action.__name__ = "deploy"
    with pytest.raises(ApprovalDenied):
        require_approval(gateway, "Proceed?")(action)()
    action.assert_not_called()
    assert _report(decision, Namespace(json=False)) == 3


@pytest.mark.parametrize("change", [
    {"prompt": "production"}, {"actor_id": 222}, {"chat_id": 222},
    {"context": {"build": "new"}}, {"kind": "question"}, {"input_type": "number"},
    {"details_url": "https://example.org"}, {"options": [Option("approve", "Approve", value=2)]},
])
def test_changed_retry_is_rejected(gateway, change):
    args = dict(prompt="staging", options=[Option("approve", "Approve", value=1)],
                idempotency_key="deploy")
    gateway.submit(**args)
    gateway.transport.press("approve")
    with pytest.raises(ValueError, match="idempotency"):
        gateway.ask(**(args | change))
    assert len(gateway.transport.sent) == 1


def test_insert_race_cannot_join_changed_request(gateway, monkeypatch):
    gateway.submit("old", idempotency_key="x")
    lookup = gateway.store.find_by_idempotency
    monkeypatch.setattr(gateway.store, "find_by_idempotency",
                        Mock(side_effect=[None, lookup("default", "x")]))
    with pytest.raises(ValueError, match="idempotency"):
        gateway.submit("new", idempotency_key="x")


@pytest.mark.parametrize("memory", [False, True])
def test_two_different_buttons_are_not_confirmation(gateway, memory):
    if memory:
        gateway.store = MemoryStore()
    req = gateway.submit("Target?", [Option(k, k, confirm=True) for k in ("stage", "prod")])
    assert not gateway.transport.press("stage").changed
    assert not gateway.transport.press("prod").changed
    assert gateway.transport.press("prod").changed
    assert gateway.get(req.id).decision.option == "prod"


def test_show_complete_diff_or_deny(gateway):
    gateway.submit("Deploy?", context={"diff": "x"*1600 + "END"})
    assert "END" in gateway.transport.last().text
    req = gateway.submit("Deploy?", context={"diff": "x"*5000})
    assert [o.id for o in gateway.get(req.id).options] == ["deny"]
    assert not gateway.transport.last().can_approve


def test_oversize_custom_actions_never_fall_back_to_last(gateway):
    with pytest.raises(ValueError, match="too long"):
        gateway.submit("x"*5000, ["hold", "deploy"])
    assert not gateway.pending()
    req = gateway.submit("Short", ["hold", "deploy"])
    assert build_keyboard(req, "demo", "demo", False) == []


def test_long_source_is_never_silently_aliased(gateway):
    with pytest.raises(ValueError, match="source"):
        gateway.submit("Deploy?", source="s"*65, idempotency_key="job")
    assert not gateway.pending()


@pytest.mark.parametrize("labels", [("x"*65, "Deny"), ("Proceed", " proceed ")])
def test_button_labels_must_remain_distinguishable(gateway, labels):
    with pytest.raises(ValueError, match="label"):
        gateway.submit("Deploy?", [Option("approve", labels[0]), Option("deny", labels[1])])
    assert not gateway.pending()


def test_oversize_preserves_custom_denial(gateway):
    deny = Option("deny", "Reject", popup="Rejected", alert=True, confirm=True, value="stop")
    req = gateway.submit("x" * 5000, [Option("approve", "Approve"), deny])
    assert gateway.get(req.id).options == (deny,)
    assert not gateway.transport.press("deny").changed
    assert gateway.transport.press("deny").changed
    assert gateway.wait_for(req.id).value == "stop"
