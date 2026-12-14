"""In-memory store: tests, demos, and single-invocation warm containers.

Nothing survives the process. Do not use it when a decision must be visible to
another process (for example a webhook deciding a request a separate CLI is
waiting on).
"""

from __future__ import annotations

from ..core.memory_store import MemoryStore

__all__ = ["MemoryStore"]
