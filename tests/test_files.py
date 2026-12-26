"""Files shown before approval: order, failure, tampering and storage."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from fakes import RecordingApi

from hitlgate import ChannelError, DeliveryUncertain, Gateway, require_approval
from hitlgate.channels.telegram import BotApi, TelegramChannel
from hitlgate.core.audit import AuditLog
from hitlgate.core.models import Action, Status
from hitlgate.core.store import Store


@pytest.fixture()
def video(tmp_path):
    path = tmp_path / "final.mp4"
    path.write_bytes(b"video bytes")
    return path


@pytest.fixture()
def telegram(settings):
    store = Store(settings.db_path)
    gateway = Gateway(settings, store, audit=AuditLog(settings.audit_path))
    gateway.transport = TelegramChannel(settings, store, api=RecordingApi())
    return gateway


@pytest.fixture()
def fake(settings):
    from hitlgate.channels.fake import FakeChannel

    gateway = Gateway(settings, Store(settings.db_path), audit=AuditLog(settings.audit_path))
    gateway.transport = FakeChannel(on_press=gateway.resolve)
    return gateway


def test_files_arrive_before_the_prompt(telegram, video, tmp_path):
    thumb = tmp_path / "thumb.jpg"
    thumb.write_bytes(b"image")
    request = telegram.submit("Publish?", files=[video, str(thumb)])
    api = telegram.transport.api
    assert [(m["source"], m["data"], m["prompts_before"]) for m in api.media] == [
        ("final.mp4", b"video bytes", 0), ("thumb.jpg", b"image", 0)]
    assert f"File 1 of 2 for #{request.id}" in api.media[0]["caption"]
    assert len(api.messages) == 1 and api.messages[0]["keyboard"]
    stored = telegram.get(request.id)
    assert stored.files == request.files and stored.files[0].label in api.messages[0]["text"]
    created = json.loads(telegram.store.events(request.id)[0]["detail"])
    assert created["d"]["files"] == [f.sha256 for f in stored.files]
    assert telegram.store.verify_chain()


@pytest.mark.parametrize("error", [ChannelError("rejected"), DeliveryUncertain("lost")])
def test_failed_file_leaves_nothing_to_approve(telegram, video, error):
    api = telegram.transport.api
    with patch.object(api, "send_file", side_effect=error):
        with pytest.raises(type(error)):
            telegram.submit("Publish?", files=[video])
    assert not api.messages and not telegram.pending()


def test_file_swapped_before_upload_is_not_sent(telegram, video):
    from hitlgate.core.files import collect_files

    refs = collect_files([video], 100)
    video.write_bytes(b"other bytes")
    with patch("hitlgate.gateway.collect_files", return_value=refs):
        with pytest.raises(ChannelError, match="changed"):
            telegram.submit("Publish?", files=[video])
    assert not telegram.transport.api.media and not telegram.transport.api.messages


def test_request_closed_during_upload_gets_no_prompt(telegram, video):
    api = telegram.transport.api

    def cancel(*args, **kwargs):
        telegram.store.close(telegram.pending()[0].id, Action.CANCEL, at=1)

    with patch.object(api, "send_file", side_effect=cancel) as send:
        with pytest.raises(ChannelError, match="closed"):
            telegram.submit("Publish?", files=[video, video])
        assert send.call_count == 1
    assert not api.messages


def test_bad_files_are_rejected_before_anything_is_stored(fake, gateway, video, tmp_path):
    empty = tmp_path / "empty.txt"
    empty.touch()
    for files, message in (([tmp_path / "missing"], "no such file"), ([tmp_path], "no such file"),
                           ([empty], "empty"), ([video] * 11, "at most"), (str(video), "list of paths")):
        with pytest.raises(ValueError, match=message):
            fake.submit("Publish?", files=files)
    fake.transport.capabilities = replace(fake.transport.capabilities, max_file_size=5)
    with pytest.raises(ValueError, match="preview copy"):
        fake.submit("Publish?", files=[video])
    # A transport that never declared file support must not silently drop them.
    with pytest.raises(ValueError, match="cannot show files"):
        gateway.submit("Publish?", files=[video])
    assert not fake.pending() and not gateway.pending()


def test_idempotency_follows_file_contents(fake, video):
    first = fake.submit("Publish?", files=[video], idempotency_key="k")
    assert fake.submit("Publish?", files=[video], idempotency_key="k").id == first.id
    video.write_bytes(b"other bytes")
    with pytest.raises(ValueError, match="idempotency conflict"):
        fake.submit("Publish?", files=[video], idempotency_key="k")


def test_files_unchanged(fake, video):
    request = fake.submit("Publish?", files=[video])
    assert fake.files_unchanged(request.id)
    video.write_bytes(b"other bytes")
    assert not fake.files_unchanged(request.id)
    video.unlink()
    assert not fake.files_unchanged(request.id)
    assert not fake.files_unchanged("unknown")


@pytest.mark.parametrize("is_async", [False, True])
@pytest.mark.parametrize("tamper", [False, True])
def test_decorator_blocks_a_file_changed_after_approval(fake, video, is_async, tamper):
    published = []
    send = fake.transport.send

    def approve(*args):
        send(*args)
        if tamper:
            video.write_bytes(b"other bytes")
        fake.transport.press("approve")

    gate = require_approval(fake, "Publish {title}?", files_from=lambda path, title: [path])
    if is_async:
        @gate
        async def publish(path, title):
            published.append(title)
        def call():
            asyncio.run(publish(video, "Launch"))
    else:
        @gate
        def publish(path, title):
            published.append(title)
        def call():
            publish(video, "Launch")

    with patch.object(fake.transport, "send", approve):
        if tamper:
            with pytest.raises(ValueError, match="changed after it was approved"):
                call()
        else:
            call()
    assert published == ([] if tamper else ["Launch"])


@pytest.mark.parametrize("name,methods", [
    ("a.MP4", ["sendVideo"]), ("a.gif", ["sendAnimation"]), ("a.mp3", ["sendAudio"]),
    ("a.pdf", ["sendDocument"]), ("wide.png", ["sendPhoto", "sendDocument"]),
])
def test_telegram_upload_kind_and_photo_fallback(settings, name, methods):
    seen = []

    def respond(http_request):
        method = http_request.url.path.rsplit("/", 1)[1]
        seen.append(method)
        assert b"payload" in http_request.read()
        if method == "sendPhoto":
            return httpx.Response(400, json={"ok": False, "description": "PHOTO_INVALID_DIMENSIONS"})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    api = BotApi(settings, httpx.Client(transport=httpx.MockTransport(respond)))
    assert api.send_file(111, name, b"payload", caption="x") == 7
    assert seen == methods


def test_lost_upload_response_is_not_resent(settings):
    calls = []

    def respond(http_request):
        calls.append(1)
        raise httpx.ReadTimeout("lost")

    api = BotApi(settings, httpx.Client(transport=httpx.MockTransport(respond)))
    with pytest.raises(DeliveryUncertain):
        api.send_file(111, "a.mp4", b"payload")
    assert len(calls) == 1


def test_cli_file_changed_after_approval_exits_nonzero(settings, video, capsys):
    from hitlgate.cli import _ask, _parser
    from hitlgate.core.models import Decision

    args = _parser().parse_args(["ask", "Publish?", "--file", str(video)])
    with patch("hitlgate.cli.Client") as factory, patch("hitlgate.cli._waiting"):
        client = factory.return_value
        client.submit.return_value.status = Status.OPEN
        client.wait_for.return_value = Decision(Status.RESOLVED, option="approve")
        for unchanged, code in ((True, 0), (False, 1)):
            client.files_unchanged.return_value = unchanged
            assert _ask(args, settings) == code
        assert client.submit.call_args.kwargs["files"] == [str(video)]
    assert "missing or has changed" in capsys.readouterr().err


def test_old_database_gains_the_files_column(settings, gateway):
    request = gateway.submit("Deploy?")
    with gateway.store._connection() as conn:
        conn.execute("ALTER TABLE requests DROP COLUMN files")
    assert Store(settings.db_path).get(request.id).files == ()


def test_disguised_file_name_is_neutralised(fake, tmp_path):
    path = tmp_path / "report\u202efdp.exe"
    path.write_bytes(b"x")
    assert fake.submit("Open?", files=[path]).files[0].name == "report_fdp.exe"


def test_wait_command_rejects_a_changed_file(fake, settings, video, capsys):
    from hitlgate.cli import main

    paths = ["--db", str(settings.db_path), "--audit-log", str(settings.audit_path)]
    request = fake.submit("Publish?", files=[video])
    fake.transport.press("approve")
    assert main([*paths, "wait", request.id]) == 0
    video.write_bytes(b"other bytes")
    assert main([*paths, "wait", request.id]) == 1
    assert "missing or has changed" in capsys.readouterr().err

    denied = fake.submit("Publish?", files=[video])
    fake.transport.press("deny")
    video.unlink()
    assert main([*paths, "wait", denied.id]) == 3


def test_cancelling_during_upload_sends_no_prompt(telegram, video):
    import threading

    uploading, finish = threading.Event(), threading.Event()
    uploads = []

    def slow(*args, **kwargs):
        uploads.append(1)
        uploading.set()
        assert finish.wait(5)

    @require_approval(telegram, "Publish?", files_from=lambda: [video, video])
    async def publish():
        raise AssertionError("must not run")

    async def run():
        task = asyncio.create_task(publish())
        assert await asyncio.to_thread(uploading.wait, 5)
        task.cancel()
        asyncio.get_running_loop().call_later(0.05, finish.set)
        with pytest.raises(asyncio.CancelledError):
            await task

    with patch.object(telegram.transport.api, "send_file", slow):
        asyncio.run(run())
    assert len(uploads) == 1  # the second file is skipped too
    assert not telegram.transport.api.messages and not telegram.pending()


def test_retry_checks_the_original_path(fake, video, tmp_path):
    request = fake.submit("Publish?", files=[video], idempotency_key="same")
    assert "path" not in request.public()["files"][0]
    copy = tmp_path / "other" / video.name
    copy.parent.mkdir()
    copy.write_bytes(video.read_bytes())
    with pytest.raises(ValueError, match="idempotency conflict"):
        fake.submit("Publish?", files=[copy], idempotency_key="same")
