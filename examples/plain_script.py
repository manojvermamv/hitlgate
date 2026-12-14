"""Plain Python: ask a question, wait, print the decision.

Runs offline: a fake transport plays the human so you can see the whole flow
without a bot token, a chat id, or a network.

    python examples/plain_script.py
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from hitlgate import FakeTransport, Gateway, Settings
from hitlgate.core.audit import AuditLog
from hitlgate.core.store import Store

DATA = Path("data")


def main() -> None:
    settings = Settings(
        allowed_users=frozenset({111}),
        chat_id=111,
        db_path=DATA / "demo.sqlite",
        audit_path=DATA / "demo-audit.jsonl",
        secret="demo-secret",
        default_timeout=30,
    )
    store = Store(settings.db_path)
    gateway = Gateway(settings, store, audit=AuditLog(settings.audit_path))
    transport = FakeTransport(on_press=gateway.resolve)
    gateway.transport = transport

    def play_human() -> None:
        # Wait until the prompt exists, then "tap" Approve.
        for _ in range(200):
            if transport.sent:
                break
            time.sleep(0.01)
        print("[human] sees the prompt on their phone:")
        print("\n".join("   | " + line for line in transport.last().text.splitlines()[:12]))
        print("[human] taps:", transport.press("approve").toast)

    threading.Thread(target=play_human, daemon=True).start()

    decision = gateway.ask(
        "Deploy build 42 to production?",
        context={"diff": "+ print('hi')\n- print('bye')", "service": "api", "version": "2.18.0"},
        source="example",
    )

    print()
    print("status :", decision.status.value)
    print("option :", decision.option, "(", decision.label, ")")
    print("actor  :", decision.actor_name)
    print("approved?" , decision.approved)
    print("audit chain intact:", store.verify_chain())


if __name__ == "__main__":
    main()
