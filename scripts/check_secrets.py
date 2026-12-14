"""Refuse to commit a real credential.

``.env`` is tracked on purpose so a fresh clone has a complete list of the
settings it needs, which means the file is also one careless paste away from
publishing a bot token. This scan runs from the ``pre-commit`` hook and can be
run by hand:

    python scripts/check_secrets.py            # staged files
    python scripts/check_secrets.py --all      # tracked files on disk

Exit code 0 means clean, 1 means something looked like a live secret.

Stdlib only: this must run before the package is installed.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Values that are obviously placeholders, not credentials.
PLACEHOLDER = re.compile(
    r"PASTE|YOUR_|CHANGEME|<[^>]+>|xxx+|placeholder|example\.com|123456789:AA|^$",
    re.IGNORECASE,
)

# (name, pattern). Each match is reported with file:line.
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Telegram bot token",
        re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),
    ),
    (
        "private key block",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ),
    (
        "AWS access key id",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "assigned secret",
        re.compile(
            r"""(?ix)
            \b(?:bot_token|token|secret|api[_-]?key|password|passwd|private[_-]?key)
            \s*[=:]\s*
            (?P<value>["']?[A-Za-z0-9_\-/+.]{24,}["']?)
            """
        ),
    ),
)

SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".gz",
    ".whl",
    ".so",
    ".dll",
    ".sqlite",
    ".db",
}
MAX_BYTES = 2_000_000


def _git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def staged_files() -> list[str]:
    out = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    return [line for line in out.splitlines() if line]


def staged_text(path: str) -> str | None:
    """Content as it will be committed, not what is on disk."""
    result = subprocess.run(
        ["git", "show", f":{path}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def disk_text(path: str) -> str | None:
    file = Path(path)
    if not file.is_file() or file.stat().st_size > MAX_BYTES:
        return None
    try:
        return file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def scan(path: str, text: str) -> list[str]:
    problems: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        for name, pattern in RULES:
            match = pattern.search(line)
            if not match:
                continue
            value = match.group("value") if "value" in (match.groupdict() or {}) else match.group(0)
            if PLACEHOLDER.search(value or ""):
                continue
            shown = value if len(value) <= 12 else f"{value[:6]}…"
            problems.append(f"{path}:{number}: {name} ({shown})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--all",
        action="store_true",
        help="scan files tracked in the index instead of staged changes",
    )
    parser.add_argument("paths", nargs="*", help="explicit files to scan")
    args = parser.parse_args(argv)

    if args.paths:
        targets = args.paths
        reader = disk_text
    elif args.all:
        targets = [p for p in _git("ls-files").splitlines() if p]
        reader = disk_text
    else:
        targets = staged_files()
        reader = staged_text

    problems: list[str] = []
    for path in targets:
        if Path(path).suffix.lower() in SKIP_SUFFIXES:
            continue
        text = reader(path)
        if text is None:
            continue
        problems.extend(scan(path, text))

    if not problems:
        return 0

    print("Refusing to commit: possible live secret(s).", file=sys.stderr)
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    print(
        "\nKeep placeholders in .env and put real values in .env.local or the "
        "environment.\nOverride once with: git commit --no-verify",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
