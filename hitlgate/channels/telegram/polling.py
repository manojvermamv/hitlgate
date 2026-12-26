"""Long polling runner. The only job: fetch updates, hand each to the channel.

Offset is persisted in the store's meta table, so restarting the process does
not replay old presses. The store's ``claim_update`` makes a replay harmless
anyway, which is what protects the webhook path.
"""

from __future__ import annotations

import logging
import time

from ...core.update import DeliveryPending, handle_update
from ..base import ChannelError
from .parse import telegram_update_id

log = logging.getLogger("hitlgate.telegram.polling")

OFFSET_KEY = "telegram_offset"
OFFSET_TIME_KEY = "telegram_offset_time"
# Telegram may randomize IDs after a week. Allow for up to a day of queued updates.
OFFSET_TTL = 6 * 86400


def polling_position(store) -> tuple[int | None, float]:
    raw_offset = store.get_meta(OFFSET_KEY)
    offset = int(raw_offset) if raw_offset else None
    last_update = float(store.get_meta(OFFSET_TIME_KEY) or 0)
    return offset, last_update


def poll_forever(channel, stop, position=None) -> None:
    """Block until ``stop`` is set, feeding every update to ``channel``."""
    name = getattr(channel.settings, "bot_name", "") or "default"
    offset, last_update = position or polling_position(channel.store)
    backoff = 1.0

    while not stop.is_set():
        try:
            if not last_update or time.time() - last_update >= OFFSET_TTL:
                offset = None
            updates = channel.api.get_updates(offset, channel.settings.poll_timeout)
            backoff = 1.0
        except Exception as exc:  # noqa: BLE001 - a poller must not die
            if "409" in str(exc) or "conflict" in str(exc).lower():
                log.warning("%s: Telegram polling conflict. Use one listener per bot. "
                            "For shared jobs use ask --submit and wait with the same database.", name)
            else:
                log.warning("%s: telegram poll failed: %s", name, exc)
            stop.wait(backoff)
            backoff = min(backoff * 2, 30.0)
            continue

        for update in updates:
            update_id = telegram_update_id(update)
            if update_id is None:
                log.warning("%s: skipping invalid Telegram update ID", name)
                continue
            try:
                result = handle_update(
                    update, store=channel.store, settings=channel.settings,
                    audit=channel.audit, channel=channel,
                )
                next_offset = update_id + 1
                channel.store.set_meta(OFFSET_KEY, str(next_offset))
                last_update = time.time()
                channel.store.set_meta(OFFSET_TIME_KEY, str(last_update))
                offset = next_offset
            except DeliveryPending:
                stop.wait(0.5)
                break
            except Exception:
                log.exception("%s: update not acknowledged, retrying from last saved offset", name)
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
