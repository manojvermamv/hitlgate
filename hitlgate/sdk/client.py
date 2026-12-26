"""Client: the gateway plus a running inbound loop, for sync and async callers.

    from hitlgate import Client

    with Client() as hitl:
        d = hitl.ask("Deploy api v2.18 to prod?", context={"diff": diff})
        if not d.approved:
            raise SystemExit("not approved")
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import replace
from typing import Any, Self

from ..config import ConfigError, Settings
from ..registry import exclusive
from ..core.audit import AuditLog
from ..core.models import Decision, Option, Request
from ..core.store import Store
from ..gateway import Gateway, normalise_options
from ..transports.base import Transport

log = logging.getLogger("hitlgate.client")

REAP_INTERVAL = 1.0
SHORT_POLL = 1  # Telegram server wait, excluding network delays and retries.


class Client:
    def __init__(
        self,
        settings: Settings | None = None,
        transport: Transport | None = None,
        *,
        start: bool = True,
        long_poll: bool = False,
    ) -> None:
        self.settings = settings or Settings.from_env()
        if not long_poll:
            self.settings = replace(
                self.settings, poll_timeout=min(self.settings.poll_timeout, SHORT_POLL)
            )
        self.store = Store(self.settings.db_path)
        self.gateway = Gateway(self.settings, self.store, audit=AuditLog(self.settings.audit_path))
        self.transport = transport or self._default_transport()
        self.gateway.transport = self.transport
        self._stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._threads: list[threading.Thread] = []
        if start:
            try:
                self.start()
            except BaseException:
                self.stop()
                raise

    def _default_transport(self) -> Transport:
        if self.settings.channel == "slack":
            from ..channels.slack import SlackChannel as DefaultChannel
        else:
            from ..channels.telegram import TelegramChannel as DefaultChannel

        return DefaultChannel(
            self.settings,
            self.store,
            on_press=self.gateway.resolve,
            on_text=self.gateway.resolve_text,
            audit=self.gateway.audit,
        )

    # -- lifecycle ----------------------------------------------------------

    def _ensure_open(self) -> None:
        if self._stop.is_set():
            raise RuntimeError("Client is closed. Create a new client after stop().")

    def start(self) -> Client:
        with self._lifecycle:  # Concurrent first calls must share one listener.
            return self._start()

    def _start(self) -> Client:
        self._ensure_open()
        if self._threads:
            return self
        name = self.settings.bot_name
        with ExitStack() as resources:
            if name:
                if self.settings.bot_mode != "polling":
                    raise ConfigError(f"{name}: webhook profile. Use submit and wait with a receiver.")
                resources.enter_context(exclusive(self.settings.db_path.parent / "polling.lock"))
                if hasattr(self.transport, "check_polling"):
                    self.transport.check_polling()
            prepare = getattr(self.transport, "prepare_polling", None)
            run = prepare() if prepare else self.transport.run_forever
            owner = resources.pop_all()
            poll = threading.Thread(target=self._poll, args=(owner, run), daemon=True,
                                    name=f"hitlgate-poll-{name or 'default'}")
            try:
                poll.start()
            except BaseException:
                owner.close()
                raise
            self._threads.append(poll)
        reap = threading.Thread(target=self._reap, daemon=True, name=f"hitlgate-reaper-{name or 'default'}")
        reap.start()
        self._threads.append(reap)
        return self

    def _poll(self, owner: ExitStack, run) -> None:
        with owner:
            run(self._stop)

    def _reap(self) -> None:
        while not self._stop.wait(REAP_INTERVAL):
            try:
                self.gateway.expire_due()
            except Exception as exc:  # noqa: BLE001 - the reaper must keep running
                log.warning("expiry sweep failed: %s", exc)

    def request_stop(self) -> None:
        """Signal all listeners before waiting for any one long poll."""
        self._stop.set()

    def stop(self) -> None:
        self.request_stop()
        with self._lifecycle:
            if not self._threads and hasattr(self.transport, "close_api"):
                self.transport.close_api()
            for thread in self._threads:
                thread.join(timeout=self.settings.poll_timeout + 5)
            self._threads.clear()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # -- API ----------------------------------------------------------------

    def ask(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Decision:
        self._ensure_open()
        return self.gateway.ask(prompt, options, **kwargs)

    def ask_text(self, prompt: str, **kwargs: Any) -> Decision:
        """Ask for a typed answer; read ``decision.value``."""
        self._ensure_open()
        return self.gateway.ask_text(prompt, **kwargs)

    def submit(self, prompt: str, options: Any = None, **kwargs: Any) -> Request:
        """Deliver without blocking (serverless: decide in a later invocation)."""
        self._ensure_open()
        return self.gateway.submit(prompt, options, **kwargs)

    def wait_for(self, request_id: str, timeout: float | None = None) -> Decision:
        """Block on a submitted request from this or another process."""
        self._ensure_open()
        return self.gateway.wait_for(request_id, timeout)

    def send_message(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self._ensure_open()
        self.gateway.send_message(text, chat_id, buttons)

    def send_photo(
        self,
        photo: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self._ensure_open()
        self.gateway.send_photo(photo, caption, chat_id, buttons)

    def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        self._ensure_open()
        self.gateway.send_document(document, caption, chat_id, buttons)

    def request_approval(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Decision:
        return self.ask(prompt, options, **kwargs)

    def ask_human(
        self,
        prompt: str,
        options: Sequence[Option] | Sequence[str] | None = None,
        **kwargs: Any,
    ) -> Decision:
        return self.ask(prompt, options, **kwargs)

    def get(self, request_id: str) -> Request | None:
        return self.gateway.get(request_id)

    def files_unchanged(self, request_id: str) -> bool:
        """Whether the files shown for this request still have the same contents."""
        return self.gateway.files_unchanged(request_id)

    def pending(self, source: str | None = None) -> list[Request]:
        return self.gateway.pending(source)

    def cancel(self, request_id: str) -> Request | None:
        self._ensure_open()
        return self.gateway.cancel(request_id)

    def record_outcome(self, request_id: str, outcome: dict[str, Any]) -> None:
        self._ensure_open()
        self.gateway.record_outcome(request_id, outcome)

    @staticmethod
    def parse_options(pairs: Sequence[str] | None) -> tuple[Option, ...]:
        if not pairs:
            return normalise_options(None)
        parsed: list[Option] = []
        for pair in pairs:
            option_id, _, label = pair.partition("=")
            parsed.append(Option(option_id.strip(), (label or option_id).strip()))
        return normalise_options(parsed)


class AsyncClient:
    """Async facade; the work happens on a thread, so blocking is contained."""

    def __init__(
        self, settings: Settings | None = None, transport: Transport | None = None,
        *, long_poll: bool = False,
    ) -> None:
        self._client = Client(settings, transport, start=False, long_poll=long_poll)
        self._started = False

    async def start(self) -> AsyncClient:
        await asyncio.to_thread(self._client.start)
        self._started = True
        return self

    async def stop(self) -> None:
        await asyncio.to_thread(self._client.stop)
        self._started = False

    async def __aenter__(self) -> Self:
        return await self.start()

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    async def ask(self, prompt: str, options: Sequence[Option] | Sequence[str] | None = None, **kwargs: Any) -> Decision:
        if not self._started:
            await self.start()
        return await asyncio.to_thread(self._client.ask, prompt, options, **kwargs)

    async def send_message(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        await asyncio.to_thread(self._client.send_message, text, chat_id, buttons)

    async def send_photo(
        self,
        photo: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        await asyncio.to_thread(self._client.send_photo, photo, caption, chat_id, buttons)

    async def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._client.send_document, document, caption, chat_id, buttons
        )

    async def request_approval(
        self, prompt: str, options: Any = None, **kwargs: Any
    ) -> Decision:
        return await self.ask(prompt, options, **kwargs)

    async def ask_human(self, prompt: str, options: Any = None, **kwargs: Any) -> Decision:
        return await self.ask(prompt, options, **kwargs)

    async def submit(self, prompt: str, options: Any = None, **kwargs: Any) -> Request:
        return await asyncio.to_thread(self._client.submit, prompt, options, **kwargs)

    async def files_unchanged(self, request_id: str) -> bool:
        return await asyncio.to_thread(self._client.files_unchanged, request_id)

    async def wait_for(self, request_id: str, timeout: float | None = None) -> Decision:
        return await asyncio.to_thread(self._client.wait_for, request_id, timeout)
