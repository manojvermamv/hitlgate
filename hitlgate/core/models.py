"""Domain types. No I/O, no Telegram, no HTTP."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .files import FileRef


class Status(str, Enum):
    OPEN = "open"
    RESOLVED = "resolved"
    EXPIRED = "expired"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self is not Status.OPEN


class Action(str, Enum):
    RESOLVE = "resolve"
    EXPIRE = "expire"
    CANCEL = "cancel"


class Kind(str, Enum):
    APPROVAL = "approval"
    QUESTION = "question"


@dataclass(frozen=True)
class Option:
    """One control the human can use.

    ``callback`` options become inline buttons. ``url`` options open a link
    instead of calling back. ``popup`` is the text shown after a press;
    ``alert=True`` shows it as a modal instead of a toast. ``confirm=True``
    requires the same person to press the same button twice.
    """

    id: str
    label: str
    popup: str | None = None
    alert: bool = False
    confirm: bool = False
    url: str | None = None
    value: Any = None

    @property
    def is_link(self) -> bool:
        return bool(self.url)


BUTTON_LABEL_LIMIT = 64


def validate_labels(options: tuple[Option, ...]) -> None:
    seen = set()
    for option in options:
        label = option.label.strip() or option.id.strip()
        if not label or len(label) > BUTTON_LABEL_LIMIT:
            raise ValueError(f"button labels must contain 1 to {BUTTON_LABEL_LIMIT} characters")
        displayed = " ".join(label.casefold().split())
        if displayed in seen:
            raise ValueError("button labels must be distinct")
        seen.add(displayed)


APPROVE = Option("approve", "Approve")
DENY = Option("deny", "Deny")


@dataclass(frozen=True)
class Decision:
    """What came back. ``option`` is None when nothing was chosen."""

    status: Status
    option: str | None = None
    label: str | None = None
    actor_id: int | str | None = None
    actor_name: str | None = None
    at: float = 0.0
    reason: str | None = None
    request_id: str | None = None
    value: Any = None

    @property
    def approved(self) -> bool:
        return self.status is Status.RESOLVED and self.option == "approve"

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "status": self.status.value,
            "option": self.option,
            "label": self.label,
            "actor_id": self.actor_id,
            "actor_name": self.actor_name,
            "at": self.at,
            "reason": self.reason,
            "value": self.value,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Decision:
        return cls(
            status=Status(data["status"]),
            option=data.get("option"),
            label=data.get("label"),
            actor_id=data.get("actor_id"),
            actor_name=data.get("actor_name"),
            at=float(data.get("at") or 0.0),
            reason=data.get("reason"),
            request_id=data.get("request_id"),
            value=data.get("value"),
        )


@dataclass
class Request:
    """A pending human decision, as stored."""

    id: str
    kind: Kind
    prompt: str
    options: tuple[Option, ...]
    context: dict[str, Any] = field(default_factory=dict)
    source: str = "default"
    chat_id: int | str | None = None
    actor_id: int | str | None = None
    status: Status = Status.OPEN
    version: int = 1
    fingerprint: str = ""
    idempotency_key: str | None = None
    created_at: float = 0.0
    expires_at: float = 0.0
    decided_at: float | None = None
    decision: Decision | None = None
    message_id: int | None = None
    outcome: dict[str, Any] | None = None
    input_type: str | None = None
    input_value: str | None = None
    confirm_at: float | None = None
    confirm_by: int | None = None
    confirm_option: str | None = None
    details_url: str | None = None
    files: tuple[FileRef, ...] = ()
    # Set only while the caller is sending; never stored.
    cancel_event: Any = field(default=None, repr=False, compare=False)

    @property
    def default_option(self) -> str:
        for option in self.options:
            if option.id == "deny":
                return "deny"
        return self.options[-1].id if self.options else "deny"

    @property
    def expects_text(self) -> bool:
        return self.input_type in {"text", "number", "rating"}

    def answer_error(self, text: str) -> str | None:
        if self.input_type == "rating" and text not in ("1", "2", "3", "4", "5"):
            return "Reply with a whole number from 1 to 5."
        if self.input_type == "number":
            try:
                if math.isfinite(float(text)) and "_" not in text:
                    return None
            except ValueError:
                pass
            return "Reply with a finite number."
        return None

    def option(self, option_id: str) -> Option | None:
        return next((o for o in self.options if o.id == option_id), None)

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "status": self.status.value,
            "source": self.source,
            "prompt": self.prompt,
            "options": [
                {
                    "id": o.id,
                    "label": o.label,
                    "popup": o.popup,
                    "alert": o.alert,
                    "confirm": o.confirm,
                    "url": o.url,
                    "value": o.value,
                }
                for o in self.options
            ],
            "context": self.context,
            "chat_id": self.chat_id,
            "actor_id": self.actor_id,
            "version": self.version,
            "fingerprint": self.fingerprint,
            "idempotency_key": self.idempotency_key,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "decided_at": self.decided_at,
            "decision": self.decision.to_dict() if self.decision else None,
            "message_id": self.message_id,
            "outcome": self.outcome,
            "input_type": self.input_type,
            "input_value": self.input_value,
            "details_url": self.details_url,
            "files": [{"name": f.name, "size": f.size, "sha256": f.sha256} for f in self.files],
        }


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def now() -> float:
    return time.time()
