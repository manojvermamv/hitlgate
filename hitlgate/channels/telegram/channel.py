"""Telegram as a channel: deliver, rewrite, answer callbacks, poll or webhook.

The class has no decision logic. Presses go to ``on_press`` (the gateway, or the
default ``core.handle`` handler when there is no blocking caller) and typed
replies go to ``on_text``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from typing import Any

from ...config import ConfigError, Settings
from ...core.audit import AuditLog
from ...core.handle import (
    PressResult,
    press_handler,
    text_handler,
)
from ...core.models import Decision, Option, Request, Status
from ...core.render import chunk
from ...core.sanitize import sanitize_value
from ...core.store import Store, StoreProtocol
from ...core.tokens import token_hash
from ..base import Capabilities, ChannelError
from .api import UPLOAD_LIMIT, BotApi
from .parse import callback_id as _callback_id
from .parse import message_location, parse_event, telegram_update_id
from .render import build_keyboard, close_body, link_keyboard

TELEGRAM_CAPABILITIES = Capabilities(
    max_text_length=4096,
    max_buttons=100,
    callback_data_limit=64,
    can_edit_message=True,
    supports_text_reply=True,
    supports_url_buttons=True,
    max_file_size=UPLOAD_LIMIT,
)


class TelegramChannel:
    name = "telegram"
    capabilities = TELEGRAM_CAPABILITIES

    def __init__(
        self,
        settings: Settings,
        store: StoreProtocol,
        *,
        api: BotApi | None = None,
        on_press: Any = None,
        on_text: Any = None,
        audit: AuditLog | None = None,
    ) -> None:
        settings.require_telegram()
        if isinstance(store, Store) and not store.bind_bot(settings.bot_token.partition(":")[0]):
            raise ConfigError("Database belongs to a different Telegram bot. "
                              "Use a separate HITL_DB or a named profile.")
        self.settings = settings
        self.store = store
        self.api = api or BotApi(settings)
        self.audit = audit
        self.on_press = on_press or press_handler(settings, store, audit)
        self.on_text = on_text or text_handler(settings, store, audit)

    # -- Channel protocol ---------------------------------------------------

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        chat_id = request.chat_id or self.settings.default_chat
        if chat_id is None:
            raise ChannelError("no chat to send to: set HITL_CHAT_ID or HITL_ALLOWED_USERS")
        keyboard = build_keyboard(
            request, self.settings.secret, token, can_approve, self.capabilities
        )
        # Files go first: Approve must not exist until every file has been delivered.
        for number, file in enumerate(request.files, 1):
            _stop_if_cancelled(request)
            try:
                data = file.read()
            except ValueError as exc:
                raise ChannelError(str(exc)) from exc
            self.api.send_file(int(chat_id), file.name, data, caption=sanitize_value(
                f"File {number} of {len(request.files)} for #{request.id}\n{file.name}"))
        if request.files:
            _stop_if_cancelled(request)
            current = self.store.get(request.id)
            if current is None or current.status is not Status.OPEN or time.time() >= current.expires_at:
                raise ChannelError("request closed before its files were delivered")
        if request.expects_text and not keyboard:
            message_id = self.api.send_message(int(chat_id), text, force_reply=True)
        else:
            message_id = self.api.send_message(int(chat_id), text, keyboard=keyboard)
        if message_id:
            self.store.set_message_ref(request.id, int(chat_id), message_id)

    def close(self, request: Request, decision: Decision, text: str) -> None:
        if not request.message_id or not request.chat_id:
            return
        if not self.capabilities.can_edit_message:
            return
        self._edit_decision(request.id, request.chat_id, request.message_id,
                            close_body(request, decision, text))

    def _edit_decision(self, request_id: str | None, chat_id: int, message_id: int,
                       text: str) -> None:
        self.api.edit_message_text(chat_id, message_id, text)
        # A fast executor may have updated the message while this edit was in flight.
        latest = self.store.get(request_id) if request_id else None
        if latest and latest.decision and latest.outcome is not None:
            current = close_body(latest, latest.decision)
            if current != text:
                self.api.edit_message_text(chat_id, message_id, current)

    def send_text(
        self,
        text: str,
        chat_id: int | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        target = chat_id or self.settings.default_chat
        if target is None:
            raise ChannelError("no chat to send to: set HITL_CHAT_ID or HITL_ALLOWED_USERS")
        keyboard = _flatten_buttons(buttons)
        parts = chunk(text)
        for index, part in enumerate(parts):
            self.api.send_message(
                int(target),
                part,
                keyboard=keyboard if index == len(parts) - 1 else None,
            )

    def send_photo(
        self,
        photo: str,
        caption: str = "",
        chat_id: int | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        target = self._media_target(chat_id)
        self.api.send_photo(
            target, photo, caption=caption, keyboard=_flatten_buttons(buttons)
        )

    def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        target = self._media_target(chat_id)
        self.api.send_document(
            target, document, caption=caption, keyboard=_flatten_buttons(buttons)
        )

    def _media_target(self, chat_id: int | None) -> int:
        target = chat_id or self.settings.default_chat
        if target is None:
            raise ChannelError("no chat to send to: set HITL_CHAT_ID or HITL_ALLOWED_USERS")
        return int(target)

    def prepare_polling(self):
        """Read the cursor on the caller thread so startup failures propagate."""
        from functools import partial
        from .polling import poll_forever, polling_position

        return partial(poll_forever, self, position=polling_position(self.store))

    def run_forever(self, stop: threading.Event) -> None:
        from .polling import poll_forever

        poll_forever(self, stop)

    # -- interactive channel ------------------------------------------------

    def parse_event(self, update: dict[str, Any]):
        return parse_event(update, self.settings.secret)

    def apply(
        self,
        result: PressResult,
        *,
        callback_id: str | None = None,
        chat_id: int | None = None,
        message_id: int | None = None,
    ) -> None:
        """Carry out a handler result: answer the press, then rewrite the prompt."""
        if callback_id:
            self.api.answer_callback(callback_id, result.toast, result.alert)
        elif result.toast:
            self.send_text(result.toast, chat_id=chat_id)
        if result.chat_text and chat_id:
            self.send_text(result.chat_text, chat_id=chat_id)
        if result.replace_text and result.request_id:
            request = self.store.get(result.request_id)
            if (request and request.chat_id and request.message_id
                    and (chat_id, message_id) == (request.chat_id, request.message_id)):
                self._edit_decision(request.id, request.chat_id, request.message_id, result.replace_text)

    # -- mode management ----------------------------------------------------

    def check_polling(self) -> None:
        info = self.api.call("getWebhookInfo", timeout=5)
        if not isinstance(info, dict) or info.get("url") != "":
            raise ConfigError("Polling requires an empty webhook registration. Check the bot with doctor.")

    def use_polling(self, *, drop_pending: bool = False) -> None:
        """Make sure no webhook is registered, or getUpdates returns 409."""
        self.api.delete_webhook(drop_pending_updates=drop_pending)

    def use_webhook(self, url: str, *, drop_pending: bool = False) -> str:
        if not url.startswith("https://"):
            raise ChannelError("Telegram requires an https:// webhook URL")
        self.api.set_webhook(
            url,
            secret_token=self.settings.webhook_secret,
            drop_pending_updates=drop_pending,
        )
        return url

    # -- helpers ------------------------------------------------------------

    def handle_raw(self, update: dict[str, Any]) -> PressResult | None:
        """Poll one update: parse, call the handler, apply the result."""
        update_id = telegram_update_id(update)
        if update_id is None:
            return None
        event = self.parse_event(update)
        if event is None:
            return None
        with self.store.processing_update(update_id) as fresh:
            result = self._dispatch(event) if fresh else PressResult("Already processed.")
        chat_id, message_id = message_location(update)
        self.apply(
            result,
            callback_id=_callback_id(update),
            chat_id=chat_id,
            message_id=message_id,
        )
        return result

    def _dispatch(self, event: Any) -> PressResult:
        if hasattr(event, "token"):
            # The legacy on_press callback has no message_id parameter.
            request = self.store.find_by_token(token_hash(event.token))
            if request and request.message_id is not None and request.message_id != event.message_id:
                return PressResult("This button belongs to a different message.", alert=True)
            return self.on_press(
                event.token,
                event.index,
                event.actor_id,
                event.actor_name,
                event.chat_id,
            )
        else:
            return self.on_text(
                event.chat_id,
                event.reply_to_message_id,
                event.actor_id,
                event.actor_name,
                event.text,
            )

    def close_api(self) -> None:
        self.api.close()


def _stop_if_cancelled(request: Request) -> None:
    if request.cancel_event is not None and request.cancel_event.is_set():
        raise ChannelError("the caller cancelled while files were being sent")


def _flatten_buttons(
    buttons: Sequence[Option] | Sequence[Sequence[Option]] | None,
) -> list[list[dict[str, Any]]] | None:
    if not buttons:
        return None
    if isinstance(buttons[0], Option):
        flat = list(buttons)  # type: ignore[arg-type]
    else:
        flat = [option for row in buttons for option in row]  # type: ignore[union-attr]
    keyboard = link_keyboard(flat)
    return keyboard or None
