"""Store contract shared by every backend.

A store is the only place that decides who won a race: ``decide`` and
``claim_update`` are atomic compare-and-set operations, so the gateway can be
restarted, duplicated, or invoked once per request in a serverless function
without ever recording two answers.
"""

from __future__ import annotations

from ..core.store import DuplicateRequest, StoreProtocol, fingerprint_of

__all__ = ["DuplicateRequest", "StoreProtocol", "fingerprint_of"]
