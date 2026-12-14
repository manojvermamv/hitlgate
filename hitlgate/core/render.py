"""Turning a request into text a human can read on a phone.

The one rule that matters: if the whole action does not fit, it is not
approvable. A truncated prompt with an Approve button is how people approve
something they did not see.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .models import Decision, Request
from .sanitize import sanitize_value

TELEGRAM_LIMIT = 4096
SAFE_LIMIT = 3800  # room for the button labels and Telegram's own padding
CONTEXT_BUDGET = 1400
ANSWER_SHOWN = 800


def render(request: Request) -> str:
    """The full message body, before any truncation decision."""
    parts: list[str] = []
    title = "Approval needed" if request.kind.value == "approval" else "Answer needed"
    parts.append(f"{title}  #{request.id}")
    parts.append("")
    parts.append(sanitize_value(request.prompt).strip())
    if request.context:
        block = json.dumps(sanitize_value(request.context), indent=2, ensure_ascii=False, default=str)
        if len(block) > CONTEXT_BUDGET:
            block = block[:CONTEXT_BUDGET].rstrip() + "\n  ... (more in the log)"
        parts.append("")
        parts.append(block)
    if request.details_url:
        parts.append("")
        parts.append(f"Details: {request.details_url}")
    if request.expects_text:
        parts.append("")
        parts.append("Reply to this message with your answer.")
    parts.append("")
    parts.append(f"expires {_when(request.expires_at)}" + f"  src {request.source}")
    return "\n".join(parts)


def fits(text: str, limit: int = SAFE_LIMIT) -> bool:
    """Whether the message can be shown whole, buttons included."""
    return len(text) <= limit


def render_deny_only(request: Request, text: str | None = None) -> str:
    """For an action too long to show: offer Deny, say why, link details if given."""
    body = text if text is not None else render(request)
    tail = f"\n\nDetails: {request.details_url}" if request.details_url else ""
    return (
        f"This action is too long to show in full ({len(body)} chars), so it cannot be "
        f"approved here. Deny it, or approve it where it was started.{tail}\n\n"
        f"#{request.id}  {sanitize_value(request.prompt)[:200]}"
    )


def render_closed(request: Request, decision: Decision | None) -> str:
    """What replaces the message once the buttons are gone."""
    if decision and decision.status.value == "resolved":
        if decision.value is not None and decision.option is None:
            answer = str(decision.value)
            if len(answer) > ANSWER_SHOWN:
                answer = answer[:ANSWER_SHOWN] + "…"
            who = decision.actor_name or (
                f"user {decision.actor_id}" if decision.actor_id else "a human"
            )
            return f"Answer from {who}:\n{answer}\n\n#{request.id}"
        who = decision.actor_name or (
            f"user {decision.actor_id}" if decision.actor_id else "a human"
        )
        return f"{decision.label or decision.option} — by {who}\n\n#{request.id}"
    if decision and decision.status.value == "expired":
        return f"Expired with no answer. Denied by timeout.\n\n#{request.id}"
    return f"Cancelled.\n\n#{request.id}"


def chunk(text: str, limit: int = SAFE_LIMIT) -> list[str]:
    """Split a long message on paragraph, then line, then word boundaries."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n\n")
        if cut < limit // 2:
            cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def _when(epoch: float) -> str:
    if not epoch:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(epoch))


def summary(request: Request, decision: Decision | None = None) -> dict[str, Any]:
    """A small dict for logs and CLI --json."""
    return {
        "id": request.id,
        "status": request.status.value,
        "kind": request.kind.value,
        "source": request.source,
        "prompt": request.prompt,
        "fingerprint": request.fingerprint,
        "input_type": request.input_type,
        "decision": decision.to_dict() if decision else None,
    }
