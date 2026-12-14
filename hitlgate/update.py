"""Public entry point for the shared update handler.

    from hitlgate.update import handle_update
    result = handle_update(update, store=store, settings=settings)
"""

from __future__ import annotations

from .core.update import UpdateResult, handle_update

__all__ = ["UpdateResult", "handle_update"]
