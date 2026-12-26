"""Slack presentation: Block Kit messages built from a request.

Prompts are raw text inside a ``rich_text`` block. Slack parses no markup there, so
agent output cannot mention people, hide a link target or imitate formatting. A
``plain_text`` section is also inert, but Slack drops its line breaks.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ...core.handle import MAX_TEXT_ANSWER
from ...core.models import Option, Request, validate_labels
from ...core.render import REPLY_HINT
from ...core.tokens import callback_data

MAX_BUTTONS = 25
ANSWER_BLOCK = "hg_answer"
ANSWER_INPUT = "hg_answer_text"
ANSWER_SEND = "hg_answer_send"


def escape(text: str) -> str:
    """Neutralise markup in fields where Slack always parses it."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _plain(text: str) -> dict[str, Any]:
    return {"type": "plain_text", "text": text, "emoji": False}


def text_blocks(text: str) -> list[dict[str, Any]]:
    if not text.strip():
        return []
    return [{"type": "rich_text", "elements": [
        {"type": "rich_text_section", "elements": [{"type": "text", "text": text}]}]}]


def prompt_blocks(request: Request, secret: str, token: str, text: str,
                  can_approve: bool) -> list[dict[str, Any]]:
    validate_labels(request.options)
    if request.expects_text:
        before, hint, after = text.rpartition("\n" + REPLY_HINT)
        if hint:
            text = before + "\nUse the box below to send" + after
    blocks = text_blocks(text)
    if request.expects_text:
        blocks.append({
            "type": "input", "block_id": ANSWER_BLOCK, "label": _plain("Your answer"),
            "element": {"type": "plain_text_input", "action_id": ANSWER_INPUT,
                        "multiline": request.input_type == "text", "max_length": MAX_TEXT_ANSWER},
        })
    buttons: list[dict[str, Any]] = []
    if request.expects_text:
        buttons.append({"type": "button", "action_id": ANSWER_SEND, "text": _plain("Send answer"),
                        "style": "primary"})
    for index, option in enumerate(request.options):
        if not can_approve and (option.id != "deny" or option.is_link):
            continue
        button: dict[str, Any] = {"type": "button", "action_id": f"hg_option_{index}",
                                  "text": _plain(option.label.strip() or option.id)}
        if option.is_link:
            button["url"] = str(option.url)
        else:
            button["value"] = callback_data(secret, token, index)
            if option.id in ("approve", "deny"):
                button["style"] = "primary" if option.id == "approve" else "danger"
        buttons.append(button)
    if buttons:
        blocks.append({"type": "actions", "elements": buttons})
    return blocks


def link_blocks(options: Sequence[Option]) -> list[dict[str, Any]]:
    """URL-only buttons for a plain message."""
    links = [{"type": "button", "action_id": f"hg_link_{index}", "url": str(option.url),
              "text": _plain(option.label.strip() or option.id)}
             for index, option in enumerate(options) if option.url]
    return [{"type": "actions", "elements": links}] if links else []
