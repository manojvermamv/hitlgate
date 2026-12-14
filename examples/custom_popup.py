"""Custom controls, offline: popup, alert, confirm, link, typed values, text.

Runs with no token and no network. A fake channel plays the human so the whole
interaction is visible in one terminal.

    python examples/custom_popup.py
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from hitlgate import Gateway, Option, Settings
from hitlgate.channels.fake import FakeChannel
from hitlgate.core.audit import AuditLog
from hitlgate.core.store import Store

DATA = Path("data")


def build():
    settings = Settings(
        allowed_users=frozenset({111}),
        chat_id=111,
        db_path=DATA / "popup-demo.sqlite",
        audit_path=DATA / "popup-demo-audit.jsonl",
        secret="popup-demo",
        default_timeout=30,
        confirm_window=60,
    )
    store = Store(settings.db_path)
    gateway = Gateway(settings, store, audit=AuditLog(settings.audit_path))
    channel = FakeChannel(store=store)
    channel.on_press = gateway.resolve
    channel.on_text = gateway.resolve_text
    gateway.transport = channel
    return gateway, channel, store


def play_when_sent(channel, action) -> threading.Thread:
    baseline = len(channel.sent)

    def run() -> None:
        for _ in range(300):
            if len(channel.sent) > baseline:
                break
            time.sleep(0.01)
        action()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def main() -> None:
    gateway, channel, store = build()

    print("== 1. a popup with alert and a typed value ==")
    option = Option(
        "rotate",
        "Rotate now",
        popup="Rotating the prod key now",
        alert=True,
        value={"scope": "prod", "kid": "k-2026-12"},
    )
    thread = play_when_sent(channel, lambda: print("  toast/alert:", channel.press("rotate").toast))
    decision = gateway.ask(
        "Rotate the production signing key?",
        options=(option, Option("later", "Later"), Option("deny", "Deny")),
        details_url="https://runbooks.example.com/rotate",
        source="popup-demo",
    )
    thread.join()
    print("  decision:", decision.option, "value:", decision.value, "alert:", bool(decision.option))

    print("\n== 2. confirm=True needs the same person twice ==")
    confirm = Option("delete", "Delete table", confirm=True)
    first: dict[str, str] = {}

    def twice() -> None:
        first["one"] = channel.press("delete").toast
        time.sleep(0.05)
        first["two"] = channel.press("delete").toast

    thread = play_when_sent(channel, twice)
    decision = gateway.ask(
        "Delete the staging table?",
        options=(confirm, Option("deny", "Deny")),
        source="popup-demo",
    )
    thread.join()
    print("  first press :", first["one"])
    print("  second press:", first["two"])
    print("  decision    :", decision.option)

    print("\n== 3. a link button decides nothing ==")
    link = Option("runbook", "Open runbook", url="https://runbooks.example.com/rotate")
    gateway.ask(
        "Review the runbook before approving?",
        options=(Option("approve", "Approve"), link, Option("deny", "Deny")),
        timeout=0.2,
        source="popup-demo",
    )
    keyboard = channel.last().buttons
    print("  buttons:", [(o.label, o.url or o.id) for row in keyboard for o in row])

    print("\n== 4. a typed answer comes back in Decision.value ==")
    thread = play_when_sent(channel, lambda: print("  replied:", channel.reply("INC-2041").chat_text))
    decision = gateway.ask_text("Which incident id should I attach?", source="popup-demo")
    thread.join()
    print("  value:", decision.value)

    print("\nallowed users:", sorted(gateway.settings.allowed_users))
    print("audit chain intact:", store.verify_chain())


if __name__ == "__main__":
    main()
