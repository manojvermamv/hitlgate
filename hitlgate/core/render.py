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
REPLY_HINT = "Reply to this message with"
SAFE_LIMIT = 3800  # room for the button labels and Telegram's own padding


def render(request: Request) -> str:
    """The full message body, before any truncation decision."""
    parts: list[str] = []
    title = "Approval needed" if request.kind.value == "approval" else "Answer needed"
    parts.append(f"{title}  #{request.id}")
    parts.append("")
    parts.append(sanitize_value(request.prompt).strip())
    if request.context:
        block = json.dumps(sanitize_value(request.context), indent=2, ensure_ascii=False, default=str)
        parts.append("")
        parts.append(block)
    if request.details_url:
        parts.append("")
        parts.append(f"Details: {sanitize_value(request.details_url)}")
    if request.files:
        parts.append("")
        parts.append("Files sent above:")
        parts.extend(f"{n}. {sanitize_value(f.label)}" for n, f in enumerate(request.files, 1))
    if request.expects_text:
        parts.append("")
        hint = {"rating": "a whole number from 1 to 5", "number": "a finite number"}
        parts.append(f"{REPLY_HINT} {hint.get(request.input_type, 'your answer')}.")
    parts.append("")
    parts.append(f"expires {format_time(request.expires_at)}" + f"  src {sanitize_value(request.source)}")
    return "\n".join(parts)


def fits(text: str, limit: int = SAFE_LIMIT) -> bool:
    """Whether the message can be shown whole, buttons included."""
    return len(text) <= limit


def render_deny_only(request: Request, text: str | None = None) -> str:
    """For an action too long to show: offer Deny, and say why."""
    body = text if text is not None else render(request)
    return (
        f"This action is too long to show in full ({len(body)} chars), so it cannot be "
        f"approved here. Only denial is available.\n\n"
        f"#{request.id}  {sanitize_value(request.prompt)[:200]}"
    )


def execution_status(request: Request) -> str:
    """Only an explicit boolean outcome attests success or failure."""
    if request.outcome is None:
        return "Execution unreported"
    ok = request.outcome.get("ok")
    if ok is True:
        return "Execution succeeded"
    if ok is False:
        return "Execution failed"
    return "Outcome recorded · check the job for details"


def render_closed(request: Request, decision: Decision | None) -> str:
    """Keep the action visible without repeating typed answers or job output."""
    if decision and decision.status.value == "resolved":
        who = decision.actor_name or f"user {decision.actor_id}"
        if decision.approved:
            title = f"Approved by {who} · {execution_status(request)}"
        elif decision.option == "deny":
            title = f"Denied by {who}"
        elif decision.option is None:
            title = f"Answer recorded from {who}"
        else:
            title = f"Selected {decision.label or decision.option} by {who}"
    elif decision and decision.status.value == "expired":
        title = "Expired with no answer. Denied by timeout."
    else:
        title = "Cancelled."
    prompt = sanitize_value(request.prompt)
    if len(prompt) > 500:
        prompt = prompt[:499] + "…"
    return f"{sanitize_value(title)}\n{prompt}\n\n#{request.id} · {sanitize_value(request.source)}"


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


def format_time(epoch: float) -> str:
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
