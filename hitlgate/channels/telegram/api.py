"""Minimal Telegram Bot API client: httpx and the five endpoints we need.

No aiogram, no telethon. ``sendMessage``, ``editMessageText``,
``answerCallbackQuery``, ``getUpdates``, and the webhook management calls.
Retries are bounded and only for transport errors and 429s.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Self

import httpx

from ...config import Settings
from ...core.logs import redact_text
from ..base import ChannelError

log = logging.getLogger("hitlgate.telegram")

MAX_ATTEMPTS = 3
BOT_TEXT_LIMIT = 4096

#: Which updates the bot asks Telegram to deliver, in either mode.
ALLOWED_UPDATES = ("message", "callback_query")


class BotApi:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        settings.require_telegram()
        self.settings = settings
        self._client = client or httpx.Client(timeout=httpx.Timeout(40.0, connect=10.0))
        self._owns_client = client is None

    # -- plumbing -----------------------------------------------------------

    def _url(self, method: str) -> str:
        return f"{self.settings.api_base}/bot{self.settings.bot_token}/{method}"

    def call(self, method: str, payload: dict[str, Any] | None = None, timeout: float = 30.0):
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = self._client.post(self._url(method), json=payload or {}, timeout=timeout)
            except httpx.HTTPError as exc:
                last = exc
                time.sleep(min(2**attempt, 5))
                continue

            if response.status_code == 429:
                retry_after = _retry_after(response)
                log.warning("telegram 429 on %s, retrying in %ss", method, retry_after)
                time.sleep(min(retry_after, 30))
                continue

            try:
                data = response.json()
            except ValueError as exc:
                raise ChannelError(
                    f"{method}: non-JSON response ({response.status_code})"
                ) from exc

            if not data.get("ok"):
                description = data.get("description") or response.text[:200]
                raise ChannelError(f"{method}: {redact_text(description)}")
            return data.get("result")

        raise ChannelError(f"{method}: giving up after {MAX_ATTEMPTS} attempts ({last})")

    # -- messages -----------------------------------------------------------

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        keyboard: list[list[dict[str, Any]]] | None = None,
    ) -> int | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:BOT_TEXT_LIMIT],
            "disable_web_page_preview": True,
        }
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        result = self.call("sendMessage", payload)
        message_id = (result or {}).get("message_id")
        return int(message_id) if message_id else None

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        keyboard: list[list[dict[str, Any]]] | None = None,
    ) -> bool:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text[:BOT_TEXT_LIMIT],
            "disable_web_page_preview": True,
        }
        payload["reply_markup"] = {"inline_keyboard": keyboard or []}
        try:
            self.call("editMessageText", payload)
            return True
        except ChannelError as exc:  # editing is best effort; never blocks a decision
            log.warning("could not edit message %s: %s", message_id, exc)
            return False

    def send_photo(
        self,
        chat_id: int,
        photo: str,
        *,
        caption: str = "",
        keyboard: list[list[dict[str, Any]]] | None = None,
    ) -> int | None:
        return self._send_media("sendPhoto", "photo", chat_id, photo, caption, keyboard)

    def send_document(
        self,
        chat_id: int,
        document: str,
        *,
        caption: str = "",
        keyboard: list[list[dict[str, Any]]] | None = None,
    ) -> int | None:
        return self._send_media(
            "sendDocument", "document", chat_id, document, caption, keyboard
        )

    def _send_media(
        self,
        method: str,
        field: str,
        chat_id: int,
        source: str,
        caption: str,
        keyboard: list[list[dict[str, Any]]] | None,
    ) -> int | None:
        payload: dict[str, Any] = {"chat_id": chat_id}
        if caption:
            payload["caption"] = caption[:1024]
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}

        text = str(source)
        if text.startswith(("http://", "https://")):
            payload[field] = text
            result = self.call(method, payload, timeout=60.0)
        else:
            path = Path(text)
            if not path.is_file():
                raise ChannelError(f"{method}: no such file: {text}")
            data = {
                key: json.dumps(value) if isinstance(value, dict) else str(value)
                for key, value in payload.items()
            }
            result = self._call_files(method, data, {field: (path.name, path.read_bytes())})
        message_id = (result or {}).get("message_id")
        return int(message_id) if message_id else None

    def _call_files(self, method: str, data: dict[str, str], files: dict[str, Any]):
        last: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                response = self._client.post(
                    self._url(method), data=data, files=files, timeout=60.0
                )
            except httpx.HTTPError as exc:
                last = exc
                time.sleep(min(2**attempt, 5))
                continue

            if response.status_code == 429:
                retry_after = _retry_after(response)
                log.warning("telegram 429 on %s, retrying in %ss", method, retry_after)
                time.sleep(min(retry_after, 30))
                continue

            try:
                payload = response.json()
            except ValueError as exc:
                raise ChannelError(
                    f"{method}: non-JSON response ({response.status_code})"
                ) from exc
            if not payload.get("ok"):
                description = payload.get("description") or response.text[:200]
                raise ChannelError(f"{method}: {redact_text(description)}")
            return payload.get("result")

        raise ChannelError(f"{method}: giving up after {MAX_ATTEMPTS} attempts ({last})")

    def answer_callback(self, callback_id: str | None, text: str, alert: bool = False) -> None:
        if not callback_id:
            return
        try:
            self.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": callback_id,
                    "text": text[:200],
                    "show_alert": alert,
                },
            )
        except ChannelError as exc:
            log.warning("answerCallbackQuery failed: %s", exc)

    # -- updates ------------------------------------------------------------

    def get_updates(
        self, offset: int | None = None, timeout: int = 25, allowed_updates: tuple[str, ...] = ALLOWED_UPDATES
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": list(allowed_updates)}
        if offset is not None:
            payload["offset"] = offset
        result = self.call("getUpdates", payload, timeout=timeout + 15)
        return list(result or [])

    def set_webhook(
        self,
        url: str,
        *,
        secret_token: str,
        drop_pending_updates: bool = False,
        allowed_updates: tuple[str, ...] = ALLOWED_UPDATES,
    ) -> bool:
        self.call(
            "setWebhook",
            {
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": list(allowed_updates),
                "drop_pending_updates": drop_pending_updates,
                "max_connections": 40,
            },
        )
        return True

    def delete_webhook(self, *, drop_pending_updates: bool = False) -> bool:
        self.call("deleteWebhook", {"drop_pending_updates": drop_pending_updates})
        return True

    def get_me(self) -> dict[str, Any]:
        return self.call("getMe") or {}

    # -- lifecycle ----------------------------------------------------------

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _retry_after(response: httpx.Response) -> int:
    try:
        payload = response.json()
        return int((payload.get("parameters") or {}).get("retry_after", 1))
    except Exception:  # noqa: BLE001
        return 1
