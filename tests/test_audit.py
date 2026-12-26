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


def test_aws_secrets_masked_without_hiding_the_target(gateway):
    from hitlgate.core.sanitize import sanitize_value

    secret = "synthetic" + "X" * 31
    for suffix in ("", " next"):
        text = sanitize_value(f"AWS_SECRET_ACCESS_KEY={secret}{suffix}")
        assert text == "AWS_SECRET_ACCESS_KEY=***REDACTED***" + suffix
    assert secret not in sanitize_value("API-Key: " + secret)
    assert secret not in sanitize_value("api-key " + secret)
    for label in ("--api-key ", "--api_key ", "api-key=", "AWS_SESSION_TOKEN: "):
        assert "private" not in sanitize_value(label + "private")
    gateway.submit(f"Delete the api-key billing-prod now? AWS_SECRET_ACCESS_KEY={secret}",
                   context={"credentials": {"AWS_SECRET_ACCESS_KEY": secret}})
    gateway.audit.write("test", "sample", credentials={"AWS_SECRET_ACCESS_KEY": secret})
    for output in (gateway.transport.last().text, gateway.settings.audit_path.read_text()):
        assert secret not in output
        assert "api-key billing-prod now?" in output


def test_json_text_secrets_masked():
    import json
    from hitlgate.core.sanitize import sanitize_value

    secret = 'synthetic "quoted" ' + "X" * 20
    for key in ("AWS_SECRET_ACCESS_KEY", "SecretAccessKey", "secret_access_key",
                "AWS_SESSION_TOKEN", "api_key", "api-key", "password"):
        assert sanitize_value({key: secret}) == {key: "***REDACTED***"}
        for separators in ((",", ":"), (", ", ": ")):
            text = json.dumps({key: secret, "target": "billing"}, separators=separators)
            masked = sanitize_value(text)
            assert "synthetic" not in masked and "X" * 20 not in masked
            assert "billing" in masked
        nested = sanitize_value(json.dumps(json.dumps({key: "synthetic"})))
        assert "synthetic" not in nested


def test_url_masking_keeps_the_target():
    from hitlgate.core.sanitize import sanitize_value

    for text in ("Deploy https://registry.example.com:5000/billing@sha256:abc",
                 "Deploy https://registry.example.com/billing:v2@sha256:abc",
                 "Rotate api_key billing-prod now?"):
        assert sanitize_value(text) == text
    for password in ("hunter2", "12345", "a/b@c"):
        assert sanitize_value(f"postgres://app:{password}@db:5432/x") == "postgres://app:***REDACTED***@db:5432/x"
    assert "hunter2" not in sanitize_value("redis://:hunter2@cache:6379")


def test_secret_masking_handles_nested_values_and_short_credentials():
    import json
    from hitlgate.core.sanitize import sanitize_value

    for text in (
        'API_KEY private',
        'postgres://app:123/private@db',
        "{'password': 'first private', 'target':'billing'}",
        json.dumps({"token": ["first", "second private"], "target": "billing"}),
        json.dumps(json.dumps({"password": "first private", "target": "billing"})),
    ):
        masked = sanitize_value(text)
        assert "private" not in masked
        if "billing" in text:
            assert "billing" in masked


def test_escaped_json_secrets_masked_without_hiding_the_command():
    from hitlgate.core.sanitize import sanitize_value

    for value in ("private", 'private \\\\\\"quoted\\\\\\" private', ""):
        text = r'Run: curl -d "{\"api_key\": \"' + value + r'\", \"env\": \"prod\"}" https://api.prod'
        assert sanitize_value(text) == (
            r'Run: curl -d "{\"api_key\": \"***REDACTED***\", \"env\": \"prod\"}" https://api.prod')
    assert "private" not in sanitize_value(r'"{\"password\": \"private and cut off')


def test_unquoted_secret_values_keep_the_rest_of_the_prompt():
    from hitlgate.core.sanitize import sanitize_value

    for value in ("None", "$TOKEN", "123private", "Bearer private", "b'first private'", "'first private'", ""):
        masked = sanitize_value("Apply {'token': " + value + ", 'target': 'billing'} and delete the database?")
        assert masked == "Apply {'token': \"***REDACTED***\", 'target': 'billing'} and delete the database?"
    assert "private" not in sanitize_value("{'token': 'first private")


def test_http_port_and_email_path_stay_visible():
    from hitlgate.core.sanitize import sanitize_value

    for text in ("DELETE https://api.prod:8443/users/bob@example.com",
                 "GET http://localhost:8080?user=bob@example.com"):
        assert sanitize_value(text) == text
    for password in ("private", "12345"):
        assert sanitize_value(f"https://app:{password}@host/x") == "https://app:***REDACTED***@host/x"


def test_escaped_json_preserves_the_field_after_trailing_backslashes():
    import json
    from hitlgate.core.sanitize import sanitize_value

    def command(secret):
        return "curl -d " + json.dumps(json.dumps({"password": secret, "target": "prod"}))

    for secret in ("private\\", "private\\\\", 'first "private" last'):
        assert sanitize_value(command(secret)) == command("***REDACTED***")


def test_authorization_scheme_does_not_expose_quoted_or_multiple_words():
    from hitlgate.core.sanitize import sanitize_value

    for value in ('Bearer "first private"', "Basic 'private'", "first private"):
        masked = sanitize_value('Apply {"authorization": ' + value + ', "target": "prod"}')
        assert "private" not in masked
        assert '"target": "prod"' in masked


def test_url_with_password_and_email_path_keeps_the_target():
    from hitlgate.core.sanitize import sanitize_value

    text = "DELETE https://app:private@api.prod:8443/users/bob@example.com"
    assert sanitize_value(text) == text.replace("private", "***REDACTED***")


def test_escaped_payload_keeps_target_in_prompt_and_audit(gateway):
    import json

    payload = json.dumps(json.dumps({"api_key": "private value", "env": "prod"}))
    target = "https://api.prod:8443/users/bob@example.com"
    gateway.submit(f"Run curl -d {payload} {target}")
    created = json.loads(gateway.audit.path.read_text().splitlines()[0])
    for text in (gateway.transport.last().text, created["prompt"]):
        assert "private" not in text
        assert "***REDACTED***" in text
        assert target in text
