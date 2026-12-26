"""One decorator, for wrapping a tool call an agent should not make alone.

    @require_approval(hitl, "Deploy {env}?")
    def deploy(env: str) -> str:
        ...
"""

from __future__ import annotations

import asyncio
import functools
import inspect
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
) -> Callable[[F], F]:
    """Wait for approval before running a sync or async function.

    ``prompt`` may use ``{arg}`` style formatting from positional or keyword arguments.
    A missing field stops the call before an incomplete prompt can be sent.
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
            return text, context

        def approve(text: str, context: dict[str, Any]) -> None:
            decision = gateway.ask(text, options, timeout=timeout, source=source, context=context)
            if not decision.approved:
                raise ApprovalDenied(decision)

        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                text, context = prepare(*args, **kwargs)
                abandoned = threading.Event()
                waiting = asyncio.create_task(asyncio.to_thread(
                    gateway.ask, text, options, timeout=timeout, source=source,
                    context=context, _cancel_event=abandoned,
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
                return await func(*args, **kwargs)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            approve(*prepare(*args, **kwargs))
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator
