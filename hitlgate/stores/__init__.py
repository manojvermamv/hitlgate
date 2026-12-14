"""Storage backends behind one protocol.

    from hitlgate.stores import open_store
    store = open_store("data/hitl.sqlite")   # SQLite
    store = open_store(":memory:")           # ephemeral

Postgres/Redis/DynamoDB/D1 plug in here later; the rest of the package only
uses ``StoreProtocol``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import DuplicateRequest, StoreProtocol, fingerprint_of
from .memory import MemoryStore
from .sqlite import SQLiteStore, Store

__all__ = [
    "DuplicateRequest",
    "MemoryStore",
    "SQLiteStore",
    "Store",
    "StoreProtocol",
    "fingerprint_of",
    "open_store",
]


def open_store(target: Any) -> StoreProtocol:
    """Return a store for a path, URL, or an existing store object."""
    if hasattr(target, "claim_update") and hasattr(target, "decide"):
        return target
    if target is None:
        return Store(Path("data/hitl.sqlite"))
    text = str(target)
    if text in (":memory:", "memory://", "mem"):
        return MemoryStore()
    if text.startswith(("postgres://", "postgresql://", "redis://", "dynamodb://")):
        raise ValueError(
            f"no store backend for {text!r} yet; pass a StoreProtocol instance instead"
        )
    return Store(Path(text))
