"""One decorator, for wrapping a tool call an agent should not make alone.

    @require_approval(hitl, "Deploy {env}?")
    def deploy(env: str) -> str:
        ...
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
import threading
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from .core.models import Decision, Option
from .gateway import Gateway

F = TypeVar("F", bound=Callable[..., Any])


class ApprovalDenied(Exception):
    """The human said no, or did not answer in time."""

    def __init__(self, decision: Decision) -> None:
        super().__init__(
            f"not approved: {decision.status.value}"
            + (f" ({decision.option})" if decision.option else "")
            + (f" [{decision.reason}]" if decision.reason else "")
        )
        self.decision = decision


def require_approval(
    gateway: Gateway,
    prompt: str,
    *,
    options: Sequence[Option] | None = None,
    timeout: float | None = None,
    source: str = "decorator",
    context_from: Callable[..., dict[str, Any]] | None = None,
    files_from: Callable[..., Sequence[str | os.PathLike[str]]] | None = None,
) -> Callable[[F], F]:
    """Wait for approval before running a sync or async function.

    ``prompt`` may use ``{arg}`` style formatting from positional or keyword arguments.
    A missing field stops the call before an incomplete prompt can be sent.

    ``files_from`` receives the call's arguments and returns the paths to show
    before the prompt. The call stops if one of them changes after approval.
    """

    def decorator(func: F) -> F:
        def prepare(*args: Any, **kwargs: Any):
            bound = inspect.signature(func).bind(*args, **kwargs)
            bound.apply_defaults()
            text = prompt.format(*args, **bound.arguments)
            context = (
                context_from(*args, **kwargs)
                if context_from
                else {"function": func.__name__}
            )
            request: dict[str, Any] = {"timeout": timeout, "source": source, "context": context}
            if files_from:
                request["files"] = list(files_from(*args, **kwargs))
            return text, request

        def check_files(decision: Decision, request: dict[str, Any]) -> None:
            if request.get("files") and not gateway.files_unchanged(decision.request_id):
                raise ValueError("a file changed after it was approved; ask again")

        def approve(text: str, request: dict[str, Any]) -> None:
            decision = gateway.ask(text, options, **request)
            if not decision.approved:
                raise ApprovalDenied(decision)
            check_files(decision, request)

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                text, request = prepare(*args, **kwargs)
                abandoned = threading.Event()
                waiting = asyncio.create_task(asyncio.to_thread(
                    gateway.ask, text, options, **request, _cancel_event=abandoned,
                ))
                try:
                    decision = await asyncio.shield(waiting)
                except asyncio.CancelledError:
                    # The worker can still be sending. Let it withdraw the prompt once delivered.
                    abandoned.set()
                    cleanup = asyncio.gather(waiting, return_exceptions=True)
                    await asyncio.wait([cleanup], timeout=5)
                    raise
                if not decision.approved:
                    raise ApprovalDenied(decision)
                await asyncio.to_thread(check_files, decision, request)
                return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            approve(*prepare(*args, **kwargs))
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator
