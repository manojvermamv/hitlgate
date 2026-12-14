"""One decorator, for wrapping a tool call an agent should not make alone.

    @require_approval(hitl, "Deploy {env}?")
    def deploy(env: str) -> str:
        ...
"""

from __future__ import annotations

import functools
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
    """Block on a human decision before running the wrapped function.

    ``prompt`` may use ``{arg}`` style formatting from the call's keyword
    arguments; anything missing is left alone rather than raising.
    """

    def decorator(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                text = prompt.format(**kwargs)
            except (KeyError, IndexError):
                text = prompt
            context = (
                context_from(*args, **kwargs)
                if context_from
                else {
                    "function": func.__name__,
                    "args": [repr(a)[:200] for a in args],
                    "kwargs": {k: repr(v)[:200] for k, v in kwargs.items()},
                }
            )
            decision = gateway.ask(
                text, options, timeout=timeout, source=source, context=context
            )
            if not decision.approved:
                raise ApprovalDenied(decision)
            return func(*args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorator
