"""Rendering rules: chunking, the 4096 limit, and the deny-only fallback."""

from __future__ import annotations

from hitlgate.core.models import Kind, Option, Request
from hitlgate.core.render import (
    SAFE_LIMIT,
    chunk,
    fits,
    render,
    render_closed,
    render_deny_only,
)


def request(prompt: str = "Deploy v2") -> Request:
    return Request(
        id="r1",
        kind=Kind.APPROVAL,
        prompt=prompt,
        options=(Option("approve", "Approve"), Option("deny", "Deny")),
        context={"diff": "+1 -1"},
        source="test",
        created_at=1_700_000_000,
        expires_at=1_700_000_600,
        fingerprint="f",
    )


def test_render_contains_id_prompt_and_expiry() -> None:
    text = render(request())
    assert "#r1" in text
    assert "Deploy v2" in text
    assert "expires" in text
    assert "+1 -1" in text


def test_short_prompt_fits() -> None:
    assert fits(render(request()))


def test_too_long_prompt_does_not_fit() -> None:
    text = render(request("x" * (SAFE_LIMIT + 10)))
    assert not fits(text)


def test_deny_only_never_offers_approval_words() -> None:
    text = render_deny_only(request("x" * (SAFE_LIMIT + 10)))
    assert "cannot be approved" in text
    assert len(text) < SAFE_LIMIT


def test_chunk_respects_limit_and_loses_nothing() -> None:
    text = "\n".join(f"line {i} " + "y" * 60 for i in range(200))
    parts = chunk(text, 500)
    assert len(parts) > 1
    assert all(len(p) <= 500 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_chunk_on_a_single_long_word() -> None:
    parts = chunk("z" * 1200, 500)
    assert all(len(p) <= 500 for p in parts)
    assert "".join(parts) == "z" * 1200


def test_closed_text_names_the_decision() -> None:
    from hitlgate.core.models import Decision, Status

    decision = Decision(status=Status.RESOLVED, option="approve", label="Approve", actor_id=111)
    assert "Approve" in render_closed(request(), decision)
    assert "Expired" in render_closed(request(), Decision(status=Status.EXPIRED))
