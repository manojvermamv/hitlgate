"""Masking for values on their way to Telegram or the audit log.

BORROWED, adapted — do not relicense.
Source: https://github.com/stand-sure-org/phlegyas
File:   phlegyas/sanitize.py
Commit: de49cb3256905c8e1829d1023db0dda54edac0d6 (2026-12-11)
Licence: MIT (see NOTICE.md)
"""

from __future__ import annotations

import re
from typing import Any

from .logs import redact_text

_SENSITIVE_KEY = re.compile(
    r"(?:password|passwd|secret|aws_secret_access_key|token|api[_-]?key|authorization|cookie|private[_-]?key)$",
    re.IGNORECASE,
)

_SENSITIVE_PATTERNS = [
    re.compile(r"(password\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(secret\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(api[_-]?key\s*[:=]\s*)(\S+)", re.IGNORECASE),
    # Keep short descriptive names in prose visible, but mask flags and long values.
    re.compile(r"((?:--api-key|api_key|apikey)\s+)\S+", re.IGNORECASE),
    re.compile(r"(api-key\s+)\S{20,}", re.IGNORECASE),
    re.compile(r"(AWS_SECRET\w*(?:\s*[:=]\s*|\s+))\S+", re.IGNORECASE),
    re.compile(r"(AWS_SESSION_TOKEN(?:\s*[:=]\s*|\s+))\S+", re.IGNORECASE),
    re.compile(r"(ANTHROPIC_API_KEY\s*=?\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(Bearer\s+)(\S+)", re.IGNORECASE),
    re.compile(r"(sk-ant-\S{4})\S+", re.IGNORECASE),
    re.compile(r"(xoxb-\S{4})\S+", re.IGNORECASE),
    re.compile(r"(token\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(ghp_)\S+", re.IGNORECASE),
    re.compile(r"(github_pat_)\S+", re.IGNORECASE),
    re.compile(r"(://[^:@]+:)\S+(?=@)", re.IGNORECASE),
]


def sanitize_value(value: Any) -> Any:
    """Recursively mask sensitive patterns in a value."""
    if isinstance(value, str):
        masked = redact_text(value)
        for pattern in _SENSITIVE_PATTERNS:
            masked = pattern.sub(lambda m: m.group(1) + "***REDACTED***", masked)
        return masked
    if isinstance(value, dict):
        return {
            k: "***REDACTED***" if _SENSITIVE_KEY.search(str(k)) else sanitize_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return type(value)(sanitize_value(item) for item in value)
    return value
