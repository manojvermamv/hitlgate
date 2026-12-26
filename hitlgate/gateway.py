"""The gateway: create a request, hand it to a channel, wait for a press.

State lives in SQLite, not in this object. The in-memory waiters are only a
wake-up mechanism, which is why a duplicate press after a restart is harmless
and why the store is the source of truth.

Inbound events do not go through here in the webhook case: ``core.handle`` owns
the decision logic and both runners call it. ``resolve`` is the same function
behind the older ``on_press`` callback, so polling and the gateway cannot drift.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections.abc import Sequence
from typing import Any

from .channels.base import ChannelError, DeliveryUncertain
from .config import ConfigError, Settings
from .core.audit import AuditLog
from .core.files import collect_files
from .core.handle import PressEvent, PressResult, TextEvent, handle_press, handle_text
from .core.models import (
    DENY,
    Action,
    Decision,
    Kind,
    Option,
    Request,
    Status,
    new_id,
    validate_labels,
)
from .core.render import SAFE_LIMIT, fits, render, render_closed, render_deny_only
from .core.store import DuplicateRequest, Store, StoreProtocol, fingerprint_of
from .core.tokens import new_token, token_hash
from .transports.base import Transport

log = logging.getLogger("hitlgate.gateway")

TEXT_INPUTS = frozenset({"text", "number", "rating"})


def normalise_options(options: Sequence[Option] | Sequence[str] | None) -> tuple[Option, ...]:
    if not options:
        return (Option("approve", "Approve"), DENY)
    out: list[Option] = []
    for raw in options:
        if isinstance(raw, Option):
            out.append(raw)
        elif isinstance(raw, str):
            out.append(Option(raw, raw.replace("_", " ").title()))
        else:  # (id, label) pairs
            out.append(Option(str(raw[0]), str(raw[1])))
    ids = [o.id for o in out]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate option ids: {ids}")
    result = tuple(out)
    validate_labels(result)
    return result


def _safe_limit(transport: Any) -> int:
    """Stay inside the channel's text budget, not just Telegram's."""
    caps = getattr(transport, "capabilities", None)
    maximum = getattr(caps, "max_text_length", None) or 4096
    # 296 chars are reserved for the footer and Telegram's own padding. A
    # channel too small to fit anything gets limit 0, so nothing is approvable.
    return max(0, min(SAFE_LIMIT, maximum - 296))


class Gateway:
    def __init__(
        self,
        settings: Settings | None = None,
        store: StoreProtocol | None = None,
        transport: Transport | None = None,
        audit: AuditLog | None = None,
        clock=time.time,
    ) -> None:
        self.settings = settings or Settings.from_env()
        self.store = store or Store(self.settings.db_path)
        self.audit = audit or AuditLog(self.settings.audit_path)
        self.transport = transport
        self.clock = clock
        self._lock = threading.Lock()
        self._events: dict[str, threading.Event] = {}
        self._results: dict[str, Decision] = {}

    # -- public API ---------------------------------------------------------

    def ask(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None = None,
        *,
        kind: Kind | str = Kind.APPROVAL,
        timeout: float | None = None,
        context: dict[str, Any] | None = None,
        source: str = "default",
        idempotency_key: str | None = None,
        chat_id: int | str | None = None,
        actor_id: int | str | None = None,
        input_type: str | None = None,
        details_url: str | None = None,
        files: Sequence[str | os.PathLike[str]] | None = None,
        _cancel_event: threading.Event | None = None,
    ) -> Decision:
        """Ask a human and block until they answer, it expires, or it is cancelled."""
        if _cancel_event is not None and _cancel_event.is_set():
            return Decision(status=Status.CANCELLED, at=self.clock(), reason="cancelled")
        request, waiter, timeout = self._create(
            prompt,
            options,
            kind=kind,
            timeout=timeout,
            context=context,
            source=source,
            idempotency_key=idempotency_key,
            chat_id=chat_id,
            actor_id=actor_id,
            input_type=input_type,
            details_url=details_url,
            files=files,
            wait=True,
            cancel_event=_cancel_event,
        )
        if waiter is None:  # an idempotent retry joined an existing request
            return self._join(request, timeout)

        decision = self._wait(request.id, waiter, request.expires_at, _cancel_event)
        self.audit.write(
            request.id,
            "decision",
            source=request.source,
            status=decision.status.value,
            option=decision.option,
            actor_id=decision.actor_id,
            reason=decision.reason,
        )
        return decision

    def submit(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None = None,
        *,
        kind: Kind | str = Kind.APPROVAL,
        timeout: float | None = None,
        context: dict[str, Any] | None = None,
        source: str = "default",
        idempotency_key: str | None = None,
        chat_id: int | str | None = None,
        actor_id: int | str | None = None,
        input_type: str | None = None,
        details_url: str | None = None,
        files: Sequence[str | os.PathLike[str]] | None = None,
    ) -> Request:
        """Create and deliver the prompt, then return without waiting.

        For serverless: ``submit`` in one invocation, ``wait_for``/``get`` in
        another, and the webhook decides in between.
        """
        request, _waiter, _timeout = self._create(
            prompt,
            options,
            kind=kind,
            timeout=timeout,
            context=context,
            source=source,
            idempotency_key=idempotency_key,
            chat_id=chat_id,
            actor_id=actor_id,
            input_type=input_type,
            details_url=details_url,
            files=files,
            wait=False,
        )
        return request

    def wait_for(self, request_id: str, timeout: float | None = None) -> Decision:
        """Block on an already submitted request; safe from any process."""
        request = self.store.get(request_id)
        if request is None:
            return Decision(status=Status.CANCELLED, at=self.clock(), reason="missing",
                            request_id=request_id)
        if request.status is not Status.OPEN and request.decision is not None:
            return request.decision
        now = self.clock()
        deadline = request.expires_at if timeout is None else min(
            request.expires_at, now + max(0.0, timeout)
        )
        event = self._register(request_id)
        return self._wait(request_id, event, deadline)

    def _create(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None,
        *,
        kind: Kind | str,
        timeout: float | None,
        context: dict[str, Any] | None,
        source: str,
        idempotency_key: str | None,
        chat_id: int | str | None,
        actor_id: int | str | None,
        input_type: str | None,
        details_url: str | None,
        files: Sequence[str | os.PathLike[str]] | None,
        wait: bool,
        cancel_event: threading.Event | None = None,
    ) -> tuple[Request, threading.Event | None, float]:
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        if not self.settings.allowed_users:
            raise ConfigError(
                "HITL_ALLOWED_USERS is empty. Nobody could answer, so refusing to ask."
            )
        if self.transport is None:
            raise RuntimeError("no transport attached; pass one or use hitlgate.Client")
        if input_type is not None and input_type not in TEXT_INPUTS:
            raise ValueError(f"input_type must be one of {sorted(TEXT_INPUTS)} or None")

        # A typed question has no buttons unless the caller asked for some.
        if input_type is not None and not options:
            opts: tuple[Option, ...] = ()
        else:
            opts = normalise_options(options)
        timeout = float(self.settings.default_timeout if timeout is None else timeout)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        source = source or "default"
        if len(source) > 64:
            raise ValueError("source must be at most 64 characters")
        kind_enum = kind if isinstance(kind, Kind) else Kind(kind)
        context_dict = dict(context or {})

        target = chat_id if chat_id is not None else self.settings.default_chat
        caps = getattr(self.transport, "capabilities", None)
        refs = collect_files(files, getattr(caps, "max_file_size", 0))
        # Left out when empty so existing idempotency keys keep matching.
        shown = {"files": [[f.name, f.sha256] for f in refs]} if refs else {}
        fingerprint = fingerprint_of(
            prompt.strip(), opts, context_dict, kind=kind_enum.value, chat_id=target,
            actor_id=actor_id, input_type=input_type, details_url=details_url, **shown,
        )

        def join_existing(existing: Request) -> tuple[Request, None, float]:
            if (not idempotency_key or existing.source != source
                    or existing.idempotency_key != idempotency_key
                    or existing.fingerprint != fingerprint or existing.files != refs):
                raise ValueError("idempotency conflict: use a new key for a changed request")
            return existing, None, timeout

        if idempotency_key is not None:
            if not idempotency_key.strip():
                raise ValueError("idempotency key must not be empty")
            existing = self.store.find_by_idempotency(source, idempotency_key)
            if existing is not None:
                return join_existing(existing)

        resolve = getattr(self.transport, "resolve_chat", None)
        if resolve is not None:  # For example a Slack member ID becomes a DM channel.
            target = resolve(target)

        created = self.clock()
        request = Request(
            id=new_id(),
            kind=kind_enum,
            prompt=prompt.strip(),
            options=opts,
            context=context_dict,
            source=source,
            chat_id=target,
            actor_id=actor_id,
            status=Status.OPEN,
            version=1,
            fingerprint=fingerprint,
            idempotency_key=idempotency_key,
            created_at=created,
            expires_at=created + timeout,
            input_type=input_type,
            details_url=details_url,
            files=refs,
        )
        text = render(request)
        can_approve = fits(text, _safe_limit(self.transport))
        if not can_approve:
            deny = next((o for o in opts if o.id == "deny" and not o.is_link), None)
            if request.expects_text or deny is None:
                raise ValueError("request too long to display safely")
            request.options = (deny,)
            text = render_deny_only(request, text)
        token = new_token()

        waiter = self._register(request.id) if wait else None
        try:
            self.store.create(request, token_hash(token))
        except DuplicateRequest as dup:
            # Lost a race on the idempotency key: join the winner.
            if waiter is not None:
                self._unregister(request.id)
            return join_existing(dup.existing)

        self.audit.write(
            request.id,
            "created",
            source=source,
            fingerprint=request.fingerprint,
            prompt=request.prompt,
            options=[o.id for o in request.options],
            expires_at=request.expires_at,
            can_approve=can_approve,
            input_type=input_type,
            **shown,
        )
        try:
            request.cancel_event = cancel_event
            self.transport.send(request, token, text, can_approve)
        except Exception as exc:
            if waiter is not None:
                self._unregister(request.id)
            uncertain = isinstance(exc, DeliveryUncertain)
            event = "delivery_uncertain" if uncertain else "send_failed"
            self.store.close(request.id, Action.CANCEL, at=self.clock(), reason=event)
            self.audit.write(request.id, event, source=source)
            if uncertain:
                raise DeliveryUncertain(str(exc), request.id) from exc
            raise
        return request, waiter, timeout

    def ask_text(
        self,
        prompt: str,
        *,
        timeout: float | None = None,
        context: dict[str, Any] | None = None,
        source: str = "default",
        idempotency_key: str | None = None,
        chat_id: int | str | None = None,
        actor_id: int | str | None = None,
        details_url: str | None = None,
        files: Sequence[str | os.PathLike[str]] | None = None,
    ) -> Decision:
        """Ask for a typed answer; the human replies to the prompt message."""
        return self.ask(
            prompt,
            kind=Kind.QUESTION,
            timeout=timeout,
            context=context,
            source=source,
            idempotency_key=idempotency_key,
            chat_id=chat_id,
            actor_id=actor_id,
            input_type="text",
            details_url=details_url,
            files=files,
        )

    def resolve(
        self,
        token: str,
        index: int,
        actor_id: int | str | None,
        actor_name: str | None,
        chat_id: int | str | None,
    ) -> PressResult:
        """Called by a channel when a human presses a button. Never raises."""
        result = handle_press(
            PressEvent(token, index, actor_id, actor_name, chat_id),
            store=self.store,
            settings=self.settings,
            audit=self.audit,
            clock=self.clock,
        )
        self._settle(result)
        return result

    def resolve_text(
        self,
        chat_id: int | str | None,
        reply_to_message_id: int | None,
        actor_id: int | str | None,
        actor_name: str | None,
        text: str,
    ) -> PressResult:
        """Called by a channel when a human replies to a text prompt."""
        result = handle_text(
            TextEvent(text, actor_id, actor_name, chat_id, reply_to_message_id),
            store=self.store,
            settings=self.settings,
            audit=self.audit,
            clock=self.clock,
        )
        self._settle(result)
        return result

    def _settle(self, result: PressResult) -> None:
        """Wake the caller and rewrite the prompt, once, when something changed."""
        if not result.changed or result.request_id is None:
            return
        request = self.store.get(result.request_id)
        if request is None or request.decision is None:
            return
        self._deliver(request.id, request.decision)
        if self.transport is not None and result.replace_text:
            self.transport.close(request, request.decision, result.replace_text)

    # -- housekeeping -------------------------------------------------------

    def get(self, request_id: str) -> Request | None:
        return self.store.get(request_id)

    def files_unchanged(self, request_id: str) -> bool:
        """Whether every file shown for this request still has the same contents.

        Call it just before using an approved file. False for an unknown request.
        """
        request = self.store.get(request_id)
        return request is not None and all(f.unchanged() for f in request.files)

    def pending(self, source: str | None = None) -> list[Request]:
        return self.store.list_open(source)

    def cancel(self, request_id: str) -> Request | None:
        closed = self.store.close(request_id, Action.CANCEL, at=self.clock(), reason="cancelled")
        if closed is None:
            return None
        self.audit.write(request_id, "cancelled")
        self._deliver(
            request_id,
            Decision(
                status=Status.CANCELLED,
                at=self.clock(),
                reason="cancelled",
                request_id=request_id,
            ),
        )
        if self.transport is not None:
            self.transport.close(closed, closed.decision or Decision(Status.CANCELLED), "")
        return closed

    def expire_due(self) -> list[str]:
        now = self.clock()
        expired = self.store.expire_due(now)
        for request_id in expired:
            request = self.store.get(request_id)
            decision = (
                request.decision
                if request and request.decision
                else Decision(Status.EXPIRED, at=now, request_id=request_id)
            )
            self.audit.write(request_id, "expired", reason="timeout")
            self._deliver(request_id, decision)
            if self.transport is not None and request is not None:
                self.transport.close(request, decision, "")
        return expired

    def record_outcome(self, request_id: str, outcome: dict[str, Any]) -> None:
        """A human authorised; this is whether the operation actually worked."""
        request = self.store.get(request_id)
        if not request or not request.decision or not request.decision.approved:
            raise ValueError("record_outcome requires an approved request")
        self.store.record_outcome(request_id, outcome)
        self.audit.write(request_id, "outcome", outcome=outcome)
        request.outcome = outcome
        if self.transport is not None:
            try:
                self.transport.close(request, request.decision, render_closed(request, request.decision))
            except Exception:
                log.warning("Outcome saved for %s but message update failed", request_id)

    def send_message(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        if self.transport is None:
            raise RuntimeError("no transport attached")
        target = chat_id if chat_id is not None else self.settings.default_chat
        if buttons is None:
            # Keep two-argument transports working; buttons are opt-in.
            self.transport.send_text(text, target)
        else:
            self.transport.send_text(text, target, buttons)

    def send_photo(
        self,
        photo: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self._send_media("send_photo", photo, caption, chat_id, buttons)

    def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self._send_media("send_document", document, caption, chat_id, buttons)

    def _send_media(self, method: str, source: str, caption: str,
                    chat_id: int | str | None, buttons: Any) -> None:
        if self.transport is None:
            raise RuntimeError("no transport attached")
        sender = getattr(self.transport, method, None)
        if sender is None:
            raise ChannelError(f"{self.transport.name} does not support {method}")
        target = chat_id if chat_id is not None else self.settings.default_chat
        sender(source, caption, chat_id=target, buttons=buttons)

    def request_approval(
        self, prompt: str, options: Sequence[Option] | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Decision:
        """Alias for :meth:`ask`, for callers that read better this way."""
        return self.ask(prompt, options, **kwargs)

    def ask_human(
        self, prompt: str, options: Sequence[Option] | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Decision:
        """Alias for :meth:`ask`, matching the tool name agents use."""
        return self.ask(prompt, options, **kwargs)

    def verify_audit_chain(self) -> bool:
        return self.store.verify_chain()

    # -- waiters ------------------------------------------------------------

    def _register(self, request_id: str) -> threading.Event:
        event = threading.Event()
        with self._lock:
            self._events[request_id] = event
        return event

    def _unregister(self, request_id: str) -> None:
        with self._lock:
            self._events.pop(request_id, None)
            self._results.pop(request_id, None)

    def _deliver(self, request_id: str, decision: Decision | None) -> None:
        if decision is None:
            return
        with self._lock:
            event = self._events.get(request_id)
            if event is not None:
                self._results[request_id] = decision
        if event is not None:
            event.set()

    def _wait(
        self, request_id: str, event: threading.Event, expires_at: float,
        cancel_event: threading.Event | None = None,
    ) -> Decision:
        """Wait for a wake-up, re-reading the store so another process can decide.

        The Event makes the common path instant; the periodic store read makes a
        decision taken by a different process (an idempotent retry joining this
        one) visible without a restart.
        """
        while True:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    self.cancel(request_id)
                except Exception:
                    self._forget(request_id)
                    raise
            remaining = max(0.0, expires_at - self.clock())
            event.wait(min(remaining, 0.5))
            with self._lock:
                decision = self._results.pop(request_id, None)
            if decision is not None:
                self._forget(request_id)
                return decision

            # Another process may have resolved or cancelled it.
            current = self.store.get(request_id)
            if current is not None and current.status is not Status.OPEN:
                self._forget(request_id)
                return current.decision or Decision(
                    status=current.status, at=self.clock(), request_id=request_id
                )
            if self.clock() >= expires_at:
                break

        # Nothing arrived: fail closed, then re-read in case we lost a race.
        request = self.store.get(request_id)
        if request is None:  # pragma: no cover - row cannot vanish
            self._forget(request_id)
            return Decision(
                status=Status.CANCELLED,
                at=self.clock(),
                reason="missing",
                request_id=request_id,
            )
        if request.status is Status.OPEN and self.clock() < request.expires_at:
            self._forget(request_id)
            return Decision(status=Status.OPEN, at=self.clock(), reason="wait_timeout",
                            request_id=request_id)
        if request.status is Status.OPEN:
            expired = Decision(
                status=Status.EXPIRED,
                at=self.clock(),
                reason="timeout",
                request_id=request_id,
            )
            closed = self.store.close(
                request_id,
                Action.EXPIRE,
                at=self.clock(),
                decision=expired,
                reason="timeout",
            )
            if closed and self.transport is not None:
                self.transport.close(closed, expired, "")
        current = self.store.get(request_id) or request
        self._forget(request_id)
        return current.decision or Decision(
            status=Status.EXPIRED,
            at=self.clock(),
            reason="timeout",
            request_id=request_id,
        )

    def _forget(self, request_id: str) -> None:
        with self._lock:
            self._events.pop(request_id, None)
            self._results.pop(request_id, None)

    def _join(self, existing: Request, timeout: float) -> Decision:
        """An idempotent retry: wait for the existing request instead of making a second one."""
        if existing.decision is not None or existing.status is not Status.OPEN:
            return existing.decision or Decision(
                status=existing.status, at=self.clock(), request_id=existing.id
            )
        event = self._register(existing.id)
        return self._wait(existing.id, event, min(existing.expires_at, self.clock() + timeout))
