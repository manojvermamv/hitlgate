"""Agent tool approval: the wrapped call cannot run unless a human says yes.

Runs offline with the fake transport. Set HITL_REAL=1 to use Telegram instead
(needs environment variables with a bot token and an allow-listed user).

    python examples/agent_tool_approval.py
    HITL_REAL=1 python examples/agent_tool_approval.py
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from hitlgate import ApprovalDenied, Client, FakeTransport, Gateway, Settings
from hitlgate.core.audit import AuditLog
from hitlgate.core.store import Store
from hitlgate.decorators import require_approval


def build_gateway(settings: Settings) -> Gateway:
    gateway = Gateway(settings, Store(settings.db_path), audit=AuditLog(settings.audit_path))
    gateway.transport = FakeTransport(on_press=gateway.resolve)
    return gateway


def main() -> None:
    real = os.getenv("HITL_REAL") == "1"
    if real:
        client = Client()  # Telegram, from the environment
        gateway = client.gateway
    else:
        client = None
        gateway = build_gateway(
            Settings(
                allowed_users=frozenset({111}),
                chat_id=111,
                db_path=Path("data/demo.sqlite"),
                audit_path=Path("data/demo-audit.jsonl"),
                secret="demo-secret",
                default_timeout=30,
            )
        )

        def play_human() -> None:
            for _ in range(300):
                sent = gateway.transport.sent
                if sent:
                    break
                time.sleep(0.01)
            print("[human] taps Deny on:", gateway.transport.sent[-1].request.prompt)
            print("[human]", gateway.transport.press("deny").toast)

        threading.Thread(target=play_human, daemon=True).start()

    @require_approval(gateway, "Run `{command}` on the production host?", source="agent")
    def run_shell(command: str) -> str:
        return f"ran: {command}"

    print("agent wants to run: rm -rf /var/lib/postgresql")
    try:
        print(run_shell(command="rm -rf /var/lib/postgresql"))
    except ApprovalDenied as denied:
        print("tool call blocked ->", denied)
        print("agent sees:", denied.decision.status.value, denied.decision.option)

    # A second call, approved this time, to show the happy path.
    if not real:

        def approve_later() -> None:
            for _ in range(300):
                if len(gateway.transport.sent) >= 2:
                    break
                time.sleep(0.01)
            print("[human] taps Approve")
            gateway.transport.press("approve")

        threading.Thread(target=approve_later, daemon=True).start()

    print(run_shell(command="echo hello"))
    if client is not None:
        client.stop()


if __name__ == "__main__":
    main()
