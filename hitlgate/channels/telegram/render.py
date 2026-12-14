"""Telegram presentation: inline keyboards, button labels, message bodies.

Buttons are built from the request's options and a signed per-request token.
Nothing here decides anything; it only turns a ``Request`` into Bot API JSON.
"""

from __future__ import annotations

from typing import Any

from ...core.models import BUTTON_LABEL_LIMIT, Decision, Option, Request, validate_labels
from ...core.render import render_closed
from ...core.tokens import callback_data
from ..base import Capabilities, ChannelError

DEFAULT_CAPABILITIES = Capabilities()


def _label(option: Option) -> str:
    text = option.label.strip() or option.id
    return text[:BUTTON_LABEL_LIMIT]


def build_keyboard(
    request: Request,
    secret: str,
    token: str,
    can_approve: bool,
    capabilities: Capabilities = DEFAULT_CAPABILITIES,
) -> list[list[dict[str, Any]]]:
    """One button per row: a link if the option has one, a callback otherwise."""
    validate_labels(request.options)
    options = list(request.options)
    if not options:
        return []
    if len(options) > capabilities.max_buttons:
        raise ChannelError(
            f"{len(options)} buttons exceeds the channel limit of {capabilities.max_buttons}"
        )

    if not can_approve:
        deny_index = next(
            (i for i, o in enumerate(options) if o.id == "deny" and not o.is_link), None
        )
        if deny_index is None:
            return []
        options = [options[deny_index]]
        indices = [deny_index]
    else:
        indices = list(range(len(options)))

    keyboard: list[list[dict[str, Any]]] = []
    for index, option in zip(indices, options):
        if option.is_link and capabilities.supports_url_buttons:
            button: dict[str, Any] = {"text": _label(option), "url": str(option.url)}
        else:
            button = {
                "text": _label(option),
                "callback_data": callback_data(secret, token, index),
            }
        keyboard.append([button])
    return keyboard


def close_body(request: Request, decision: Decision, text: str = "") -> str:
    """What replaces the prompt once it is decided, always within one message."""
    body = text or render_closed(request, decision)
    return body[:4096]


def link_keyboard(options: list[Option]) -> list[list[dict[str, Any]]]:
    """URL-only buttons, for a plain message or a closed prompt."""
    rows: list[list[dict[str, Any]]] = []
    for option in options:
        if option.url:
            rows.append([{"text": _label(option), "url": str(option.url)}])
    return rows
