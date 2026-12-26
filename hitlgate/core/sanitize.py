"""Masking for values on their way to Telegram or the audit log.

BORROWED, adapted — do not relicense.
Source: https://github.com/stand-sure-org/phlegyas
File:   phlegyas/sanitize.py
Commit: de49cb3256905c8e1829d1023db0dda54edac0d6 (2026-12-11)
Licence: MIT (see NOTICE.md)
"""

from __future__ import annotations

import json
import re
from typing import Any

from .logs import redact_text

_KEYS = (r"(?:password|passwd|secret|secret[_-]?(?:access[_-]?)?key|token|api[_-]?key"
         r"|authorization|cookie|private[_-]?key)")
_SENSITIVE_KEY = re.compile(_KEYS + "$", re.IGNORECASE)

_QUOTED_KEY = re.compile(_KEYS + r"""["']\s*:\s*""", re.IGNORECASE)
_DECODER = json.JSONDecoder()


def _mask_fields(text: str) -> str:
    """Replace complete JSON values without reformatting the rest of the prompt."""
    parts = []
    end = 0
    while match := _QUOTED_KEY.search(text, end):
        start = match.end()
        parts.append(text[end:start])
        try:
            _, end = _DECODER.raw_decode(text, start)
        except (ValueError, RecursionError):
            # Python-style single quotes or malformed input. Fail closed on truncation.
            quoted = re.match(r"'(?:[^'\\]|\\.)*'", text[start:])
            end = start + quoted.end() if quoted else len(text)
        parts.append('"***REDACTED***"')
    return "".join(parts) + text[end:]


_SENSITIVE_PATTERNS = [
    re.compile(r"(password\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(secret\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(api[_-]?key\s*[:=]\s*)(\S+)", re.IGNORECASE),
    # Keep short descriptive names in prose visible, but mask flags and long values.
    re.compile(r"(API_KEY\s+)\S+"),
    re.compile(r"(--api[_-]?key\s+)\S+", re.IGNORECASE),
    re.compile(r"(api[_-]?key\s+)\S{20,}", re.IGNORECASE),
    re.compile(r"(AWS_SECRET\w*(?:\s*[:=]\s*|\s+))\S+", re.IGNORECASE),
    re.compile(r"(AWS_SESSION_TOKEN(?:\s*[:=]\s*|\s+))\S+", re.IGNORECASE),
    re.compile(r"(ANTHROPIC_API_KEY\s*=?\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(Bearer\s+)(\S+)", re.IGNORECASE),
    re.compile(r"(sk-ant-\S{4})\S+", re.IGNORECASE),
    re.compile(r"(xoxb-\S{4})\S+", re.IGNORECASE),
    re.compile(r"(token\s*=\s*)(\S+)", re.IGNORECASE),
    re.compile(r"(ghp_)\S+", re.IGNORECASE),
    re.compile(r"(github_pat_)\S+", re.IGNORECASE),
    # URL credentials, but not host:port/image@digest or a tag before a digest.
    re.compile(r"(://[^\s/:@]*:)(?!\d+/[^\s@]+@sha\d+:)\S+(?=@)", re.IGNORECASE),
]


def sanitize_value(value: Any) -> Any:
    """Recursively mask sensitive patterns in a value."""
    if isinstance(value, str):
        masked = redact_text(value)
        if masked.lstrip().startswith('"') and r'\"' in masked:
            # A whole JSON document may itself be encoded as a JSON string.
            try:
                decoded = json.loads(masked)
            except (ValueError, RecursionError):
                pass
            else:
                cleaned = sanitize_value(decoded)
                if cleaned != decoded:
                    return json.dumps(cleaned, ensure_ascii=False)
        masked = _mask_fields(masked)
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
