"""Manual end-to-end with a real bot. Not part of the test suite.

    cp .env.example .env.local      # TELEGRAM_BOT_TOKEN + HITL_ALLOWED_USERS = your id
    python examples/manual_e2e.py

It checks the five things a remote approval channel must get right:
  1. approve on the phone resumes the script;
  2. silence becomes a deny;
  3. a second tap on a decided request is refused;
  4. a tap from someone not allow-listed is refused;
  5. a typed reply comes back in Decision.value.
"""

from __future__ import annotations

import sys

from pathlib import Path

from hitlgate import Client, Status, load_env_file


def pause(msg: str) -> None:
    input(f"\n--- {msg}\n    press Enter when ready... ")


def main() -> int:
    load_env_file(Path(".env.local"))
    with Client() as client:
        print("bot:", client.settings.bot_token.split(":")[0] + ":…")
        print("allow-listed users:", sorted(client.settings.allowed_users))

        pause("Test 1: approve. Tap APPROVE on your phone.")
        decision = client.ask(
            "E2E test 1: press Approve to continue.",
            timeout=120,
            source="e2e",
            context={"step": 1},
        )
        ok1 = decision.status is Status.RESOLVED and decision.option == "approve"
        print("  ->", decision.to_dict())
        print("  PASS" if ok1 else "  FAIL: expected approve")

        pause("Test 2: timeout. Do NOT tap anything; wait for the timeout.")
        decision = client.ask("E2E test 2: do not answer this one.", timeout=20, source="e2e")
        ok2 = decision.status is Status.EXPIRED and not decision.approved
        print("  ->", decision.to_dict())
        print("  PASS" if ok2 else "  FAIL: expected expired/deny")

        pause("Test 3: double tap. Tap Approve TWICE quickly on the same message.")
        decision = client.ask("E2E test 3: tap Approve twice.", timeout=120, source="e2e")
        ok3 = decision.status is Status.RESOLVED
        print("  ->", decision.to_dict())
        print("  PASS (first tap wins; you should have seen 'Already recorded')"
              if ok3 else "  FAIL: expected the first tap to win")

        pause("Test 4: stranger. Ask someone else (or a second account) to tap Deny.")
        decision = client.ask("E2E test 4: only an allow-listed user may answer.", timeout=60, source="e2e")
        ok4 = decision.status is Status.EXPIRED
        print("  ->", decision.to_dict())
        print("  PASS" if ok4 else "  FAIL: a stranger's tap was accepted")
        print("  (check data/audit.jsonl for a 'not_allowed' row)")

        pause("Test 5: typed answer. Reply to the prompt message with any text.")
        decision = client.ask_text("E2E test 5: reply to this message with any text.", timeout=120, source="e2e")
        ok5 = decision.status is Status.RESOLVED and bool(decision.value)
        print("  ->", decision.to_dict())
        print("  PASS" if ok5 else "  FAIL: expected the typed reply in decision.value")

        pause("Done. Press Enter to verify the audit chain.")
        print("audit chain intact:", client.store.verify_chain())
        return 0 if all([ok1, ok2, ok3, ok4, ok5]) else 1


if __name__ == "__main__":
    sys.exit(main())
