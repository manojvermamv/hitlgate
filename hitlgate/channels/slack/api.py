"""Minimal Slack Web API client over httpx.

Posting a message is never repeated once Slack might have received it, so a lost reply cannot produce a second prompt.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from ...config import Settings
from ...core.logs import TokenRedactingFilter, redact_text
from ..base import ChannelError, DeliveryUncertain

log = logging.getLogger("hitlgate.slack")

API = "https://slack.com/api/"
MAX_ATTEMPTS = 3
_CREATES = frozenset({"chat.postMessage"})
# Slack documents these as errors after which part of the call may have happened.
_MAYBE_DONE = frozenset({"fatal_error", "internal_error", "service_unavailable", "request_timeout"})
_ADVICE = {
    "invalid_auth": "check SLACK_BOT_TOKEN and SLACK_APP_TOKEN",
    "not_allowed_token_type": "SLACK_BOT_TOKEN must start with xoxb- and SLACK_APP_TOKEN with xapp-",
    "account_inactive": "the app was removed from the workspace; reinstall it",
    "token_revoked": "reinstall the app and update the token",
    "missing_scope": "reinstall the app with the scopes from hitl slack manifest",
    "not_in_channel": "invite the app to the channel with /invite",
    "channel_not_found": "check HITL_CHAT_ID and invite the app to private channels",
    "user_not_found": "check the Slack member ID",
}


class SlackApi:
    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        settings.require_slack()
        logger = logging.getLogger("httpx")
        if not any(isinstance(f, TokenRedactingFilter) for f in logger.filters):
            logger.addFilter(TokenRedactingFilter())
        self.settings = settings
        self._client = client or httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0))
        self._owns_client = client is None

    # -- plumbing -----------------------------------------------------------

    def call(self, method: str, *, app_token: bool = False, form: dict[str, Any] | None = None,
             **payload: Any) -> dict[str, Any]:
        token = self.settings.app_token if app_token else self.settings.bot_token
        body: dict[str, Any] = {"data": form} if form is not None else {"json": payload}
        response = self._request(method, API + method, method in _CREATES,
                                 headers={"Authorization": f"Bearer {token}"}, **body)
        try:
            data = response.json()
        except ValueError:
            data = None
        creates = method in _CREATES
        if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
            if creates:
                raise DeliveryUncertain(_uncertain(method))
            raise ChannelError(f"{method}: invalid response ({response.status_code})")
        if not data["ok"]:
            error = str(data.get("error") or "unknown_error")
            if creates and error in _MAYBE_DONE:
                raise DeliveryUncertain(_uncertain(method))
            advice = _ADVICE.get(error)
            raise ChannelError(f"{method}: {redact_text(error)}" + (f". Fix: {advice}" if advice else ""))
        data["_scopes"] = response.headers.get("x-oauth-scopes", "")
        return data

    def _request(self, name: str, url: str, creates: bool, **kwargs: Any) -> httpx.Response:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(url, **kwargs)
            except httpx.HTTPError as exc:
                before_send = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                if creates and not before_send:
                    raise DeliveryUncertain(_uncertain(name)) from exc
                if attempt == MAX_ATTEMPTS:
                    raise ChannelError(f"{name}: {type(exc).__name__} after {attempt} attempts") from exc
                time.sleep(2 ** (attempt - 1))
                continue
            if response.status_code == 429:
                raw = response.headers.get("retry-after", "1")
                delay = max(1, int(raw)) if raw.isdecimal() else 1
                if attempt == MAX_ATTEMPTS or delay > 30:
                    raise ChannelError(f"{name}: rate limited, retry after {delay}s")
                log.warning("slack 429 on %s, retrying in %ss", name, delay)
                time.sleep(delay)
                continue
            if creates and response.is_server_error:
                raise DeliveryUncertain(_uncertain(name))
            return response
        raise AssertionError("unreachable")  # pragma: no cover

    # -- messages -----------------------------------------------------------

    def post_message(self, channel: str, text: str, blocks: list[dict[str, Any]]) -> tuple[str, str]:
        """Return the conversation ID and message timestamp."""
        data = self.call("chat.postMessage", channel=channel, text=text, blocks=blocks,
                         unfurl_links=False, unfurl_media=False)
        if not isinstance(data.get("channel"), str) or not isinstance(data.get("ts"), str):
            raise DeliveryUncertain(_uncertain("chat.postMessage"))
        return data["channel"], data["ts"]

    def update_message(self, channel: str, ts: str, text: str, blocks: list[dict[str, Any]]) -> bool:
        try:
            self.call("chat.update", channel=channel, ts=ts, text=text, blocks=blocks)
            return True
        except ChannelError as exc:  # editing is best effort; never blocks a decision
            log.warning("could not update a message: %s", exc)
            return False

    def respond(self, response_url: str, text: str) -> None:
        """Tell only the person who acted. The URL comes with their action."""
        if not response_url.startswith("https://hooks.slack.com/"):
            return
        try:
            response = self._client.post(response_url, timeout=10.0, json={
                "response_type": "ephemeral", "replace_original": False, "text": text})
            if not response.is_success:
                log.warning("could not show a notice: HTTP %s", response.status_code)
        except httpx.HTTPError as exc:
            log.warning("could not show a notice: %s", type(exc).__name__)

    def open_dm(self, user: str) -> str:
        data = self.call("conversations.open", users=user)
        channel = (data.get("channel") or {}).get("id")
        if not isinstance(channel, str):
            raise ChannelError("conversations.open: no conversation returned")
        return channel

    # -- files --------------------------------------------------------------

    def upload(self, name: str, data: bytes) -> str:
        """Store one file privately. Nobody sees it until ``share_files``."""
        ticket = self.call("files.getUploadURLExternal", form={"filename": name, "length": len(data)})
        url, file_id = ticket.get("upload_url"), ticket.get("file_id")
        if not isinstance(url, str) or not url.startswith("https://") or not isinstance(file_id, str):
            raise ChannelError("files.getUploadURLExternal: invalid response")
        response = self._request("file upload", url, False, content=data, timeout=120.0,
                                 headers={"Content-Type": "application/octet-stream"})
        if not response.is_success:
            raise ChannelError(f"file upload: HTTP {response.status_code}")
        return file_id

    def share_files(self, channel: str, files: list[tuple[str, str]], comment: str = "") -> None:
        """Post one message that shows the uploaded files. ``comment`` is Slack markup.

        Naming a channel in ``completeUploadExternal`` would share them in the
        background, sometimes after a later message. Linking to private uploads
        from an ordinary message keeps the order and still shows them inline.
        """
        done = self.call("files.completeUploadExternal",
                         files=[{"id": file_id, "title": title} for file_id, title in files])
        links = {f.get("id"): f.get("permalink") for f in done.get("files") or [] if isinstance(f, dict)}
        shown = []
        for file_id, title in files:
            link = links.get(file_id)
            if not isinstance(link, str) or not link.startswith("https://"):
                raise ChannelError("files.completeUploadExternal: a file is missing from the response")
            label = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "_")
            shown.append(f"<{link}|{label}>")
        self.call("chat.postMessage", channel=channel, text="\n".join([comment, *shown] if comment else shown))

    # -- inbound ------------------------------------------------------------

    def open_socket_url(self) -> str:
        url = self.call("apps.connections.open", app_token=True).get("url")
        if not isinstance(url, str) or not url.startswith("wss://"):
            raise ChannelError("apps.connections.open: invalid response")
        return url

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


def _uncertain(method: str) -> str:
    return f"Delivery uncertain for {method}. Slack may have received the message."
