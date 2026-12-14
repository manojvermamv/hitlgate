from __future__ import annotations

import time
from pathlib import Path

import pytest

from hitlgate.config import Settings
from hitlgate.core.audit import AuditLog
from hitlgate.core.store import Store
from hitlgate.gateway import Gateway
from hitlgate.transports.fake import FakeTransport


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token="123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ",
        allowed_users=frozenset({111}),
        chat_id=111,
        db_path=tmp_path / "hitl.sqlite",
        audit_path=tmp_path / "audit.jsonl",
        secret="test-secret",
        default_timeout=5.0,
    )


@pytest.fixture()
def gateway(settings: Settings) -> Gateway:
    gateway = Gateway(settings, Store(settings.db_path), audit=AuditLog(settings.audit_path))
    transport = FakeTransport(on_press=gateway.resolve)
    gateway.transport = transport
    return gateway


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False
