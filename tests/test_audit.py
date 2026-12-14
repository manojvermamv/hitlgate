"""Audit log: masks secrets, survives bad input, stays one line per record."""

from __future__ import annotations

from hitlgate.core.audit import AuditLog
from hitlgate.core.logs import TokenRedactingFilter


def test_secrets_are_masked(tmp_path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.write("r1", "created", prompt="export API_KEY=supersecret123", note="token=abcdef")
    line = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "supersecret123" not in line
    assert "abcdef" not in line
    assert "REDACTED" in line


def test_long_fields_are_clipped(tmp_path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.write("r1", "created", prompt="x" * 10_000)
    raw = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert len(raw) <= 9000
    assert "more]" in raw


def test_unwritable_path_does_not_raise(tmp_path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("not a directory")
    AuditLog(blocked / "audit.jsonl").write("r1", "created")  # must not raise


def test_log_filter_redacts_tokens() -> None:
    import io
    import logging

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("hitlgate.test.redaction")
    logger.addHandler(handler)
    logger.addFilter(TokenRedactingFilter())
    logger.error("failed with 123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ")
    assert "AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ" not in stream.getvalue()
    assert "REDACTED_TOKEN" in stream.getvalue()


def test_child_logger_records_are_redacted_via_root_handler() -> None:
    """A child logger's record must be masked even though filters are per-logger."""
    import io
    import logging

    from hitlgate.core.logs import install_redaction

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.ERROR)
    try:
        install_redaction()
        logging.getLogger("hitlgate.telegram.child").error(
            "poll failed with 123456789:AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ"
        )
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)

    assert "AAbbCCddEEffGGhhIIjjKKllMMnnOOppQQ" not in stream.getvalue()
    assert "REDACTED_TOKEN" in stream.getvalue()
