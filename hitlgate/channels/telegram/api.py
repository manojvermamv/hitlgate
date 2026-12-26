"""Minimal Telegram Bot API client: httpx and the five endpoints we need.

No aiogram, no telethon. ``sendMessage``, ``editMessageText``,
``answerCallbackQuery``, ``getUpdates``, and the webhook management calls.
Message creation retries only before transmission or after a rate rejection.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Self

import httpx

from ...config import Settings
from ...core.logs import TokenRedactingFilter, redact_text
from ..base import ChannelError, DeliveryUncertain

log = logging.getLogger("hitlgate.telegram")

MAX_ATTEMPTS = 3
BOT_TEXT_LIMIT = 4096
UPLOAD_LIMIT = 50_000_000
PHOTO_LIMIT = 10_000_000
_INLINE_KINDS = {
    ".jpg": "photo", ".jpeg": "photo", ".png": "photo", ".webp": "photo",
    ".mp4": "video", ".gif": "animation", ".mp3": "audio", ".m4a": "audio",
}

#: Which updates the bot asks Telegram to deliver, in either mode.
ALLOWED_UPDATES = ("message", "callback_query")


class BotApi:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        settings.require_telegram()
        logger = logging.getLogger("httpx")
        if not any(isinstance(f, TokenRedactingFilter) for f in logger.filters):
            logger.addFilter(TokenRedactingFilter())
        self.settings = settings
        self._client = client or httpx.Client(timeout=httpx.Timeout(40.0, connect=10.0))
        self._owns_client = client is None

    # -- plumbing -----------------------------------------------------------

    def _url(self, method: str) -> str:
        return f"{self.settings.api_base}/bot{self.settings.bot_token}/{method}"

    def call(self, method: str, payload: dict[str, Any] | None = None, timeout: float = 30.0):
        return self._post(method, timeout, json=payload or {})

    def _post(self, method: str, timeout: float, **body: Any):
        creates_message = method.startswith("send")
        uncertain = f"Delivery uncertain for {method}. Telegram may have received the message."
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(self._url(method), timeout=timeout, **body)
            except httpx.HTTPError as exc:
                before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                if creates_message and not before_send:
                    raise DeliveryUncertain(uncertain) from exc
                if attempt == MAX_ATTEMPTS:
                    raise ChannelError(f"{method}: {type(exc).__name__} after {attempt} attempts") from exc
                time.sleep(2 ** (attempt - 1))
                continue

            if response.status_code == 429:
                delay = _retry_after(response)
                if attempt == MAX_ATTEMPTS or delay > 30:
                    raise ChannelError(f"{method}: rate limited, retry after {delay}s")
                log.warning("telegram 429 on %s, retrying in %ss", method, delay)
                time.sleep(delay)
                continue

            if creates_message and (response.status_code == 408 or response.is_server_error):
                raise DeliveryUncertain(uncertain)
            try:
                data = response.json()
            except ValueError:
                data = None
            if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
                if creates_message and not response.is_client_error:
                    raise DeliveryUncertain(uncertain)
                raise ChannelError(f"{method}: invalid response ({response.status_code})")
            if not response.is_success or not data["ok"]:
                description = data.get("description") or f"HTTP {response.status_code}"
                raise ChannelError(f"{method}: {redact_text(str(description))}")
            result = data.get("result")
            if creates_message:
                message_id = result.get("message_id") if isinstance(result, dict) else None
                if type(message_id) is not int or message_id <= 0:
                    raise DeliveryUncertain(uncertain)
            return result

    # -- messages -----------------------------------------------------------

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        keyboard: list[list[dict[str, Any]]] | None = None,
        force_reply: bool = False,
    ) -> int | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:BOT_TEXT_LIMIT],
            "disable_web_page_preview": True,
        }
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        elif force_reply:
            payload["reply_markup"] = {"force_reply": True}
        result = self.call("sendMessage", payload)
        return result["message_id"]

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
            result = self._post(method, 60.0, data=data, files={field: (path.name, path.read_bytes())})
        return result["message_id"]

    def send_file(self, chat_id: int, name: str, data: bytes, *, caption: str = "") -> int:
        """Upload one file, shown inline when Telegram can play or display its type."""
        suffix = Path(name).suffix.lower()
        kind = _INLINE_KINDS.get(suffix, "document")
        if kind == "photo" and len(data) > PHOTO_LIMIT:
            kind = "document"
        fields = {"chat_id": str(chat_id), "caption": caption[:1024]}
        while True:
            extra = {"supports_streaming": "true"} if kind == "video" else {}
            try:
                result = self._post(f"send{kind.title()}", 120.0, data={**fields, **extra},
                                    files={kind: (name, data)})
                return result["message_id"]
            except DeliveryUncertain:
                raise
            except ChannelError as exc:
                if kind == "document":
                    raise
                # For example an image with unusual dimensions. The original still opens.
                log.warning("could not show %s inline, sending it as a document: %s", name, exc)
                kind = "document"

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
        return max(1, int((payload.get("parameters") or {}).get("retry_after", 1)))
    except Exception:  # noqa: BLE001
        return 1
