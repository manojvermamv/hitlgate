"""Log redaction so a bot token never reaches a log file.

BORROWED, adapted — do not relicense.
Source: https://github.com/nexteralabs/tg_gateway
File:   src/tg_gateway/core/security.py (``TokenRedactingFilter``)
Commit: 9d2615a75d9122cf1f4fb826f01c61479ab57a7c (2026-12-11)
Licence: MIT (see NOTICE.md)

Adaptation: only the filter is kept; ``setup_secure_logging`` was rewritten to
take a logger list so this package does not touch the root logger behind the
caller's back.
"""

from __future__ import annotations

import logging
import re
import traceback


class TokenRedactingFilter(logging.Filter):
    """Redact bot tokens, one-time Slack URLs and HMAC signatures from log records."""

    token_pattern = re.compile(
        r"\d{5,}:[A-Za-z0-9_-]{20,}"
        r"|\bx(?:ox[a-z]|app)-[A-Za-z0-9-]{10,}"  # Slack
        r"|(?<=://hooks\.slack\.com/)\S+|(?<=://files\.slack\.com/upload/)\S+|(?<=[?&]ticket=)[^\s&]+"
    )
    signature_pattern = re.compile(r"sha256=[a-fA-F0-9]{64}")

    def filter(self, record: logging.LogRecord) -> bool:
        # httpx formats URL objects lazily, including the token in the path.
        if record.name == "httpx" and record.args:
            record.msg = self._redact(record.getMessage())
            record.args = ()
        if record.msg:
            record.msg = self._redact(str(record.msg))
        if record.args:
            record.args = tuple(
                self._redact(str(arg)) if isinstance(arg, str) else arg
                for arg in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        if record.exc_info:
            # Render here so the formatter cannot print the raw traceback.
            text = "".join(traceback.format_exception(*record.exc_info))
            record.exc_text = self._redact(text)
            record.exc_info = None
        return True

    def _redact(self, text: str) -> str:
        text = self.token_pattern.sub("[REDACTED_TOKEN]", text)
        return self.signature_pattern.sub("[REDACTED_SIGNATURE]", text)


def redact_text(text: str) -> str:
    """Redact tokens/signatures in a plain string (for error messages)."""
    text = TokenRedactingFilter.token_pattern.sub("[REDACTED_TOKEN]", text)
    return TokenRedactingFilter.signature_pattern.sub("[REDACTED_SIGNATURE]", text)


def install_redaction(*loggers: logging.Logger) -> None:
    """Attach the redaction filter to the given loggers and to every root handler.

    Filters on a logger do not run for records propagated *through* it, so the
    root handlers are covered too: that is what catches ``hitlgate.telegram``
    and ``httpx`` when they propagate to the console.
    """
    handlers = logging.getLogger().handlers
    for handler in handlers:
        if not any(isinstance(f, TokenRedactingFilter) for f in handler.filters):
            handler.addFilter(TokenRedactingFilter())
    for logger in loggers:
        if not any(isinstance(f, TokenRedactingFilter) for f in logger.filters):
            logger.addFilter(TokenRedactingFilter())
