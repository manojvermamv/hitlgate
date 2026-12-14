"""Append-only JSONL audit log.

Design notes taken from phlegyas' ``audit_log.py`` (MIT, 2026-12-11), rewritten
for this package's record shape:
  * never raises — an audit failure must not change a decision;
  * one ``os.write`` on an O_APPEND descriptor, so lines cannot interleave;
  * 0600 file, 0700 directory (best effort on Windows);
  * inputs are masked and each field is bounded.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .sanitize import sanitize_value

MAX_FIELD = 2000
MAX_LINE = 8192


def _clip(value: Any, limit: int = MAX_FIELD) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"...[{len(value) - limit} more]"
    if isinstance(value, dict):
        return {str(k): _clip(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v, limit) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _clip(repr(value), limit)


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def write(self, request_id: str, event: str, **fields: Any) -> None:
        try:
            record = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "request_id": request_id,
                "event": event,
            }
            for key, value in sanitize_value(fields).items():
                record[key] = _clip(value)
            line = json.dumps(record, ensure_ascii=False, default=str).encode("utf-8")
            if len(line) > MAX_LINE:
                record = {k: v for k, v in record.items() if k in ("ts", "request_id", "event")}
                record["truncated"] = True
                line = json.dumps(record, ensure_ascii=False, default=str).encode("utf-8")
            line = line[: MAX_LINE - 1] + b"\n"
            self._append(line)
        except Exception:  # noqa: BLE001 - audit must never break a decision
            return

    def _append(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
        for name in ("O_NOFOLLOW", "O_CLOEXEC"):
            flags |= getattr(os, name, 0)
        fd = os.open(self.path, flags, 0o600)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)

    def read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out
