"""Slack channel. Decisions stay in ``core``; this only speaks Slack.

Slack identifies a message by a timestamp such as ``1734567890.123456``. It is
stored as the integer ``1734567890123456``, which the database keeps exactly.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ...config import ConfigError, Settings
from ...core.audit import AuditLog
from ...core.handle import PressEvent, PressResult, TextEvent
from ...core.models import Decision, Option, Request, Status
from ...core.render import chunk, render_closed
from ...core.sanitize import sanitize_value
from ...core.store import Store, StoreProtocol
from ...core.tokens import parse_callback
from ..base import Capabilities, ChannelError
from .api import SlackApi
from .render import (
    ANSWER_BLOCK,
    ANSWER_INPUT,
    ANSWER_SEND,
    MAX_BUTTONS,
    escape,
    link_blocks,
    prompt_blocks,
    text_blocks,
)

BOT_OWNER = "slack"
SLACK_CAPABILITIES = Capabilities(
    max_text_length=4096,
    max_buttons=MAX_BUTTONS - 1,  # leaves room for "Send answer"
    callback_data_limit=2000,
    max_file_size=100_000_000,
)


def ts_to_id(ts: Any) -> int | None:
    match = re.fullmatch(r"(\d{1,12})\.(\d{6})", ts) if isinstance(ts, str) else None
    return int(match[1] + match[2]) if match else None


def id_to_ts(message_id: int) -> str:
    return f"{message_id // 1_000_000}.{message_id % 1_000_000:06d}"


class SlackChannel:
    name = "slack"
    capabilities = SLACK_CAPABILITIES

    def __init__(
        self,
        settings: Settings,
        store: StoreProtocol,
        *,
        api: SlackApi | None = None,
        on_press: Any = None,
        on_text: Any = None,
        audit: AuditLog | None = None,
    ) -> None:
        settings.require_slack()
        if isinstance(store, Store) and not store.bind_bot(BOT_OWNER):
            raise ConfigError("Database belongs to a Telegram bot. Use a separate HITL_DB for Slack.")
        self.settings = settings
        self.store = store
        self.api = api or SlackApi(settings)
        self.audit = audit
        self._dms: dict[str, str] = {}

    # -- Channel protocol ---------------------------------------------------

    def resolve_chat(self, chat_id: Any) -> str:
        """Turn a member ID into the DM it stands for, before a request is stored."""
        if chat_id is None:
            raise ChannelError("no chat to send to: set HITL_CHAT_ID or HITL_ALLOWED_USERS")
        target = str(chat_id)
        if target[:1] not in "UW":
            return target
        if target not in self._dms:
            self._dms[target] = self.api.open_dm(target)
        return self._dms[target]

    def send(self, request: Request, token: str, text: str, can_approve: bool) -> None:
        channel = self.resolve_chat(request.chat_id or self.settings.default_chat)
        if len(request.options) > self.capabilities.max_buttons:
            raise ChannelError(f"{len(request.options)} buttons exceeds the channel limit of "
                               f"{self.capabilities.max_buttons}")
        blocks = prompt_blocks(request, self.settings.secret, token, text, can_approve)
        if request.files:
            uploaded = []
            for file in request.files:
                _stop_if_cancelled(request)
                try:
                    data = file.read()
                except ValueError as exc:
                    raise ChannelError(str(exc)) from exc
                uploaded.append((self.api.upload(file.name, data), sanitize_value(file.name)))
            self._stop_if_closed(request)
            # Files go first: Approve must not exist until every file has been delivered.
            self.api.share_files(channel, uploaded, f"Files for #{request.id}")
            self._stop_if_closed(request)
        title = "Approval needed" if request.kind.value == "approval" else "Answer needed"
        preview = " ".join(str(sanitize_value(request.prompt)).split())[:150]
        channel, ts = self.api.post_message(channel, escape(f"{title}: {preview}"), blocks)
        message_id = ts_to_id(ts)
        if message_id is not None:
            self.store.set_message_ref(request.id, channel, message_id)

    def _stop_if_closed(self, request: Request) -> None:
        _stop_if_cancelled(request)
        current = self.store.get(request.id)
        if current is None or current.status is not Status.OPEN or time.time() >= current.expires_at:
            raise ChannelError("request closed before its files were delivered")

    def close(self, request: Request, decision: Decision, text: str) -> None:
        if request.message_id and request.chat_id:
            self._show_decision(request, text or render_closed(request, decision))

    def _show_decision(self, request: Request, text: str) -> None:
        def update(body: str) -> None:
            self.api.update_message(str(request.chat_id), id_to_ts(request.message_id),
                                    escape(body.splitlines()[0]), text_blocks(body))
        update(text)
        # A fast executor may have recorded its outcome while this update was in flight.
        latest = self.store.get(request.id)
        if latest and latest.decision and latest.outcome is not None:
            current = render_closed(latest, latest.decision)
            if current != text:
                update(current)

    def send_text(
        self,
        text: str,
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        channel = self.resolve_chat(chat_id or self.settings.default_chat)
        parts = chunk(text)
        for index, part in enumerate(parts):
            blocks = text_blocks(part)
            if index == len(parts) - 1:
                blocks += link_blocks(_flat(buttons))
            self.api.post_message(channel, escape(part[:150]), blocks)

    def send_document(
        self,
        document: str,
        caption: str = "",
        chat_id: int | str | None = None,
        buttons: Sequence[Option] | Sequence[Sequence[Option]] | None = None,
    ) -> None:
        path = Path(document)
        if not path.is_file():
            raise ChannelError(f"Slack needs a local file path: {document}")
        if path.stat().st_size > self.capabilities.max_file_size:
            raise ChannelError(f"{path.name} is larger than this channel accepts")
        channel = self.resolve_chat(chat_id or self.settings.default_chat)
        self.api.share_files(channel, [(self.api.upload(path.name, path.read_bytes()), path.name)],
                             escape(caption))
        links = link_blocks(_flat(buttons))
        if links:
            self.api.post_message(channel, "Links", links)

    send_photo = send_document  # Slack previews images itself.

    # -- inbound ------------------------------------------------------------

    def prepare_polling(self) -> Any:
        """Connect on the caller's thread so a bad token stops startup."""
        from .socket import prepare

        return prepare(self)

    def run_forever(self, stop: threading.Event) -> None:
        self.prepare_polling()(stop)

    def check_polling(self) -> None:
        self.api.call("auth.test")

    def use_polling(self, *, drop_pending: bool = False) -> None:
        raise ConfigError("Slack does not queue taps while hitlgate is offline. Remove --drop-pending.")

    def parse_event(self, update: dict[str, Any]) -> PressEvent | TextEvent | None:
        """Decode one Socket Mode payload, or None when it is not an answer."""
        try:
            return self._parse(update)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return None

    def _parse(self, update: dict[str, Any]) -> PressEvent | TextEvent | None:
        payload = update["payload"]
        if payload["type"] != "block_actions":
            return None
        action, user, box = payload["actions"][0], payload["user"], payload["container"]
        message_id = ts_to_id(box["message_ts"])
        if message_id is None or not isinstance(user["id"], str):
            return None
        name = user.get("username") or user.get("name")
        if action["action_id"] == ANSWER_SEND:
            typed = payload["state"]["values"][ANSWER_BLOCK][ANSWER_INPUT].get("value") or ""
            return TextEvent(typed, user["id"], name, box["channel_id"], message_id, message_id)
        press = parse_callback(self.settings.secret, action.get("value") or "")
        if press is None:
            return None
        return PressEvent(token=press.token, index=press.index, actor_id=user["id"], actor_name=name,
                          chat_id=box["channel_id"], message_id=message_id)

    def finish(self, result: PressResult, response_url: str) -> None:
        """Show the outcome after it has been committed and acknowledged."""
        request = self.store.get(result.request_id) if result.request_id else None
        settled = bool(result.changed and request and request.decision)
        if request and request.decision and request.message_id and (settled or result.replace_text):
            self._show_decision(request, result.replace_text or render_closed(request, request.decision))
        # The rewritten message already says it; notices are for everything else.
        routine = settled and (not result.toast or result.toast.startswith("Recorded: "))
        if result.toast and not routine:
            self.api.respond(response_url, escape(result.toast))

    def close_api(self) -> None:
        self.api.close()


def _stop_if_cancelled(request: Request) -> None:
    if request.cancel_event is not None and request.cancel_event.is_set():
        raise ChannelError("the caller cancelled while files were being sent")


def _flat(buttons: Any) -> list[Option]:
    if not buttons:
        return []
    return [o for row in buttons for o in ([row] if isinstance(row, Option) else row)]
