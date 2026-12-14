"""Long polling runner. The only job: fetch updates, hand each to the channel.

Offset is persisted in the store's meta table, so restarting the process does
not replay old presses. The store's ``claim_update`` makes a replay harmless
anyway, which is what protects the webhook path.
"""

from __future__ import annotations

import logging

from ...core.update import handle_update
from ..base import ChannelError

log = logging.getLogger("hitlgate.telegram.polling")

OFFSET_KEY = "telegram_offset"


def poll_forever(channel, stop) -> None:
    """Block until ``stop`` is set, feeding every update to ``channel``."""
    raw_offset = channel.store.get_meta(OFFSET_KEY)
    offset = int(raw_offset) if raw_offset else None
    backoff = 1.0

    while not stop.is_set():
        try:
            updates = channel.api.get_updates(offset, channel.settings.poll_timeout)
            backoff = 1.0
        except Exception as exc:  # noqa: BLE001 - a poller must not die
            if "409" in str(exc) or "conflict" in str(exc).lower():
                log.warning("Telegram polling conflict. Use one listener per bot. "
                            "For shared jobs use ask --submit and wait with the same database.")
            else:
                log.warning("telegram poll failed: %s", exc)
            stop.wait(backoff)
            backoff = min(backoff * 2, 30.0)
            continue

        for update in updates:
            update_id = update.get("update_id")
            try:
                result = handle_update(
                    update, store=channel.store, settings=channel.settings,
                    audit=channel.audit, channel=channel,
                )
                if update_id is not None:
                    next_offset = int(update_id) + 1
                    channel.store.set_meta(OFFSET_KEY, str(next_offset))
                    offset = next_offset
            except Exception:
                log.exception("update not acknowledged, retrying from last saved offset")
                stop.wait(backoff)
                break  # Never acknowledge a later update before this one.
            try:
                if not result.handled:
                    continue
                channel.apply(
                    result.press,
                    callback_id=result.callback_id,
                    chat_id=result.chat_id,
                    message_id=result.message_id,
                )
            except ChannelError as exc:
                log.warning("could not answer update: %s", exc)
            except Exception:  # one bad update must not stop polling
                log.exception("unexpected error while handling update")

    channel.close_api()


__all__ = ["OFFSET_KEY", "poll_forever"]
