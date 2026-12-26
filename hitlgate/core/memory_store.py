"""In-memory store. For tests, demos and single-shot serverless invocations.

Same contract as ``Store`` (SQLite), including the atomic claim semantics: a
lock plus a check-and-set is the in-process equivalent of a conditional UPDATE.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
import hashlib
import json
import threading
import time
from typing import Any

from . import state
from .models import Action, Decision, Request, Status
from .store import DuplicateRequest


class MemoryStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._requests: dict[str, Request] = {}
        self._tokens: dict[str, str] = {}
        self._idem: dict[tuple[str, str], str] = {}
        self._messages: dict[tuple[int, int], str] = {}
        self._events: list[dict[str, Any]] = []
        self._meta: dict[str, str] = {}
        self._updates: set[str] = set()

    # -- requests -----------------------------------------------------------

    def create(self, request: Request, token_digest: str | None) -> Request:
        with self._lock:
            if request.id in self._requests:
                raise DuplicateRequest(copy.deepcopy(self._requests[request.id]))
            if token_digest is not None and token_digest in self._tokens:
                raise DuplicateRequest(copy.deepcopy(self._requests[self._tokens[token_digest]]))
            if request.idempotency_key is not None:
                key = (request.source, request.idempotency_key)
                if key in self._idem:
                    raise DuplicateRequest(copy.deepcopy(self._requests[self._idem[key]]))
                self._idem[key] = request.id
            self._requests[request.id] = copy.deepcopy(request)
            if token_digest is not None:
                self._tokens[token_digest] = request.id
            if request.chat_id is not None and request.message_id is not None:
                self._messages[(request.chat_id, request.message_id)] = request.id
            self._event_locked(request.id, "created", None, {"status": request.status.value})
            return copy.deepcopy(request)

    def get(self, request_id: str) -> Request | None:
        with self._lock:
            found = self._requests.get(request_id)
            return copy.deepcopy(found) if found else None

    def find_by_token(self, token_digest: str) -> Request | None:
        with self._lock:
            request_id = self._tokens.get(token_digest)
            return self.get(request_id) if request_id else None

    def find_by_idempotency(self, source: str, key: str) -> Request | None:
        with self._lock:
            request_id = self._idem.get((source, key))
            return self.get(request_id) if request_id else None

    def find_by_message(self, chat_id: int | str | None, message_id: int) -> Request | None:
        if chat_id is None:
            return None
        with self._lock:
            request_id = self._messages.get((chat_id, message_id))
            request = self._requests.get(request_id) if request_id else None
            if request is None or request.status is not Status.OPEN or not request.expects_text:
                return None
            return copy.deepcopy(request)

    def list_open(self, source: str | None = None) -> list[Request]:
        with self._lock:
            rows = [
                copy.deepcopy(r)
                for r in self._requests.values()
                if r.status is Status.OPEN and (source is None or r.source == source)
            ]
        return sorted(rows, key=lambda r: r.created_at)

    def set_message_ref(self, request_id: str, chat_id: int | str, message_id: int) -> None:
        with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                return
            request.chat_id = chat_id
            request.message_id = message_id
            self._messages[(chat_id, message_id)] = request_id

    # -- transitions --------------------------------------------------------

    def begin_confirm(self, request_id: str, actor_id: int | str, at: float, window: float, option_id: str) -> bool:
        cutoff = at - max(0.0, window)
        with self._lock:
            request = self._requests.get(request_id)
            if request is None or request.status is not Status.OPEN:
                return False
            fresh = (
                request.confirm_at is not None
                and request.confirm_at >= cutoff
                and request.confirm_by == actor_id
                and request.confirm_option == option_id
            )
            if fresh:
                return False
            request.confirm_at = at
            request.confirm_by = actor_id
            request.confirm_option = option_id
            return True

    def decide(
        self,
        request_id: str,
        option_id: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None:
        with self._lock:
            request = self._requests.get(request_id)
            if request is None or not state.can(request.status, Action.RESOLVE):
                return None
            if token_digest is not None and self._tokens.get(token_digest) != request_id:
                return None
            option = request.option(option_id)
            if option is None:
                return None
            request.status = Status.RESOLVED
            request.version += 1
            request.decided_at = at
            request.confirm_at = None
            request.confirm_by = None
            request.confirm_option = None
            request.decision = Decision(
                status=Status.RESOLVED,
                option=option.id,
                label=option.label,
                actor_id=actor_id,
                actor_name=actor_name,
                at=at,
                request_id=request_id,
                value=option.value,
            )
            self._event_locked(
                request_id,
                "resolved",
                actor_id,
                {"option": option.id, "label": option.label, "actor_name": actor_name},
            )
            return copy.deepcopy(request)

    def answer_text(
        self,
        request_id: str,
        text: str,
        *,
        actor_id: int | str | None,
        actor_name: str | None,
        at: float,
        token_digest: str | None = None,
    ) -> Request | None:
        with self._lock:
            request = self._requests.get(request_id)
            if request is None or not state.can(request.status, Action.RESOLVE):
                return None
            if not request.expects_text or request.answer_error(text):
                return None
            if token_digest is not None and self._tokens.get(token_digest) != request_id:
                return None
            request.status = Status.RESOLVED
            request.version += 1
            request.decided_at = at
            request.input_value = text
            request.confirm_at = None
            request.confirm_by = None
            request.confirm_option = None
            request.decision = Decision(
                status=Status.RESOLVED,
                option=None,
                label="Text answer",
                actor_id=actor_id,
                actor_name=actor_name,
                at=at,
                request_id=request_id,
                value=text,
            )
            self._event_locked(request_id, "answered_text", actor_id, {"chars": len(text)})
            return copy.deepcopy(request)

    def close(
        self,
        request_id: str,
        action: Action,
        *,
        at: float,
        decision: Decision | None = None,
        reason: str = "",
    ) -> Request | None:
        with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                return None
            try:
                target = state.next_status(request.status, action)
            except state.TransitionError:
                return None
            request.status = target
            request.version += 1
            request.decided_at = at
            request.confirm_at = None
            request.confirm_by = None
            request.confirm_option = None
            request.decision = decision or Decision(
                status=target, at=at, request_id=request_id, reason=reason or None
            )
            self._event_locked(
                request_id, target.value, None, {"reason": reason} if reason else {}
            )
            return copy.deepcopy(request)

    def expire_due(self, at: float) -> list[str]:
        with self._lock:
            due = [
                r.id for r in self._requests.values() if r.status is Status.OPEN and r.expires_at <= at
            ]
        expired: list[str] = []
        for request_id in due:
            if self.close(
                request_id,
                Action.EXPIRE,
                at=at,
                decision=Decision(
                    status=Status.EXPIRED, at=at, reason="timeout", request_id=request_id
                ),
                reason="timeout",
            ):
                expired.append(request_id)
        return expired

    def record_outcome(self, request_id: str, outcome: dict[str, Any]) -> None:
        with self._lock:
            request = self._requests.get(request_id)
            if request is None:
                return
            request.outcome = copy.deepcopy(outcome)
            self._event_locked(request_id, "outcome", None, outcome)

    # -- dedupe -------------------------------------------------------------

    @contextmanager
    def processing_update(self, update_id: str | int):
        with self._lock:
            key = str(update_id)
            yield key not in self._updates
            self._updates.add(key)

    def claim_update(self, update_id: str | int) -> bool:
        key = str(update_id)
        with self._lock:
            if key in self._updates:
                return False
            self._updates.add(key)
            return True

    # -- events -------------------------------------------------------------

    def _event_locked(
        self, request_id: str, event_type: str, actor_id: int | str | None, detail: dict[str, Any]
    ) -> None:
        body = json.dumps(
            {"r": request_id, "t": event_type, "d": detail}, sort_keys=True, default=str
        )
        prev = self._events[-1]["hash"] if self._events else None
        digest = hashlib.sha256(((prev or "") + body).encode("utf-8")).hexdigest()
        self._events.append(
            {
                "seq": len(self._events) + 1,
                "request_id": request_id,
                "at": time.time(),
                "type": event_type,
                "actor_id": actor_id,
                "detail": body,
                "prev_hash": prev,
                "hash": digest,
            }
        )

    def events(self, request_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [copy.deepcopy(e) for e in self._events if e["request_id"] == request_id]

    def verify_chain(self) -> bool:
        with self._lock:
            prev: str | None = None
            for event in self._events:
                digest = hashlib.sha256(
                    ((prev or "") + event["detail"]).encode("utf-8")
                ).hexdigest()
                if event["prev_hash"] != prev or event["hash"] != digest:
                    return False
                prev = event["hash"]
            return True

    # -- meta ---------------------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            return self._meta.get(key)

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._meta[key] = value
