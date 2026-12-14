"""The action lifecycle. Pure functions, no storage.

    open --resolve--> resolved
    open --expire---> expired
    open --cancel---> cancelled

A terminal state never moves again, which is what makes a duplicate or delayed
Telegram delivery harmless.
"""

from __future__ import annotations

from .models import Action, Status

_TRANSITIONS: dict[tuple[Status, Action], Status] = {
    (Status.OPEN, Action.RESOLVE): Status.RESOLVED,
    (Status.OPEN, Action.EXPIRE): Status.EXPIRED,
    (Status.OPEN, Action.CANCEL): Status.CANCELLED,
}


class TransitionError(Exception):
    """The action does not apply to the current status."""


def next_status(current: Status, action: Action) -> Status:
    target = _TRANSITIONS.get((current, action))
    if target is None:
        raise TransitionError(f"cannot {action.value} a request that is {current.value}")
    return target


def can(current: Status, action: Action) -> bool:
    return (current, action) in _TRANSITIONS
