"""SQLite store: the default. One file, WAL, conditional writes.

Works from a CLI, a daemon thread, and a function invocation that mounts a
writable disk. It is *not* shared between machines; use a network store for
that (see ``docs/SERVERLESS.md``).
"""

from __future__ import annotations

from ..core.store import SQLiteStore, Store

__all__ = ["SQLiteStore", "Store"]
