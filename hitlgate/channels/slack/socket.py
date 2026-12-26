"""Socket Mode listener: one outgoing WebSocket, no public URL.

A press is committed first, acknowledged second and shown last. If the commit
fails there is no acknowledgement, so Slack shows the person an error and they
can press again.
"""

from __future__ import annotations

import json
import logging
from functools import partial
from typing import Any

from ...config import ConfigError
from ...core.update import DeliveryPending, handle_update
from ..base import ChannelError

log = logging.getLogger("hitlgate.slack.socket")

RECV_WAIT = 0.5
# WebSocket debug frames include private answers and one-time tickets.
_wire_log = logging.Logger("hitlgate.slack.wire", level=logging.WARNING)


def _connect(channel) -> Any:
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    url = channel.api.open_socket_url()
    try:
        # The URL holds a one-time ticket. Never include it in an error.
        # Entering explicitly works on every supported version; run() closes the socket.
        return connect(url, logger=_wire_log, open_timeout=10, close_timeout=2, max_size=4_000_000).__enter__()
    except (OSError, WebSocketException) as exc:
        raise ChannelError(f"Slack socket: {type(exc).__name__}") from None


def prepare(channel):
    try:
        import websockets.sync.client  # noqa: F401
    except ImportError:
        raise ConfigError('Slack needs an extra package. Install "hitlgate[slack]".') from None
    return partial(run, channel, _connect(channel))


def run(channel, socket, stop) -> None:
    from websockets.exceptions import WebSocketException

    backoff = 1.0
    try:
        while not stop.is_set():
            if socket is None:
                try:
                    socket = _connect(channel)
                except Exception as exc:  # noqa: BLE001 - the listener must not die
                    log.warning("could not reconnect to Slack: %s", exc)
                    stop.wait(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue
            try:
                raw = socket.recv(timeout=RECV_WAIT)
            except TimeoutError:
                continue
            except (OSError, WebSocketException) as exc:
                log.info("Slack connection ended (%s), reconnecting", type(exc).__name__)
                socket = _discard(socket)
                # Stops a connection that dies at once from reconnecting in a tight loop.
                stop.wait(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            try:
                keep = _receive(channel, socket, raw, stop)
                backoff = 1.0
            except Exception:  # noqa: BLE001 - one bad message must not stop listening
                log.exception("could not handle a Slack message")
                keep = True
            if not keep:
                socket = _discard(socket)
    finally:
        _discard(socket)
        channel.close_api()


def _discard(socket) -> None:
    if socket is not None:
        try:
            socket.close()
        except Exception as exc:  # noqa: BLE001
            log.debug("closing the Slack socket failed: %s", type(exc).__name__)
    return None


def _receive(channel, socket, raw, stop) -> bool:
    """Handle one frame. False asks for a fresh connection."""
    message = json.loads(raw)
    kind = message.get("type")
    if kind == "hello":
        if message.get("num_connections", 1) > 1:
            log.warning("Another listener uses this Slack app. Slack sends each tap to only one of them, "
                        "so run one listener, or share one database.")
        return True
    if kind == "disconnect":
        if message.get("reason") == "link_disabled":
            log.warning("Socket Mode was turned off in the Slack app settings")
            stop.wait(5)
        return False
    envelope = message.get("envelope_id")
    if not isinstance(envelope, str):
        return True

    payload = message.get("payload") or {}
    update = {"update_id": f"slack:{envelope}", "payload": payload}
    for attempt in range(5):
        try:
            result = handle_update(update, store=channel.store, settings=channel.settings,
                                   audit=channel.audit, channel=channel)
            break
        except DeliveryPending:
            # The sender is still saving the prompt's message ID.
            if attempt == 4 or stop.wait(0.4):
                return True
        except Exception:  # noqa: BLE001
            log.exception("answer not saved, so it is not acknowledged")
            return True
    socket.send(json.dumps({"envelope_id": envelope}))
    if result.action:
        try:
            channel.finish(result.press, str(payload.get("response_url") or ""))
        except Exception:  # noqa: BLE001 - feedback only; the decision is already saved
            log.exception("could not show the result in Slack")
    return True
