"""Slack channel against a fake Web API and a real local WebSocket server."""

import json
import threading
import time
from dataclasses import replace
from unittest.mock import patch

import httpx
import pytest
from websockets.sync.server import serve

from hitlgate import ChannelError, Client, ConfigError, DeliveryUncertain, Option, Settings
from hitlgate.channels.slack import SlackApi, SlackChannel
from hitlgate.channels.slack.channel import id_to_ts, ts_to_id
from hitlgate.core.models import Status
from hitlgate.core.store import Store
from hitlgate.stores import MemoryStore

BOT = "xoxb-" + "1" * 12 + "-" + "a" * 24
APP = "xapp-1-A000-" + "b" * 24
HOOK = "https://hooks.slack.com/actions/T1/1/x"


class FakeSlack:
    """Answers Web API calls and pushes Socket Mode envelopes."""

    def __init__(self):
        self.calls, self.acks, self.connections, self.count = [], [], [], 0
        self.replies = {}
        self.server = serve(self._session, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.server.socket.getsockname()[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _session(self, connection):
        connection.send(json.dumps({"type": "hello", "num_connections": 1}))
        self.connections.append(connection)
        for frame in connection:
            self.acks.append(json.loads(frame)["envelope_id"])

    def respond(self, request):
        if request.url.host == "hooks.slack.com":
            self.calls.append(("notice", json.loads(request.content)))
            return httpx.Response(200)
        if request.url.host == "files.slack.com":
            self.calls.append(("bytes", request.content))
            return httpx.Response(200)
        method = request.url.path.removeprefix("/api/")
        is_json = request.headers["content-type"].startswith("application/json")
        self.calls.append((method, json.loads(request.content) if is_json else request.content.decode()))
        assert request.headers["authorization"] == f"Bearer {APP if method.startswith('apps.') else BOT}"
        if method in self.replies:
            reply = self.replies[method]
            return reply() if callable(reply) else reply
        self.count += 1
        extra = {
            "conversations.open": {"channel": {"id": "D0DM00001"}},
            "chat.postMessage": {"channel": "D0DM00001", "ts": f"1734567890.{self.count:06d}"},
            "files.getUploadURLExternal": {"upload_url": "https://files.slack.com/upload/v1/x",
                                           "file_id": f"F{self.count}"},
        }.get(method, {})
        if method == "files.completeUploadExternal":
            extra = {"files": [{"id": f["id"], "permalink": f"https://x.slack.com/files/{f['id']}"}
                               for f in self.calls[-1][1]["files"]]}
        return httpx.Response(200, json={"ok": True, **extra},
                              headers={"x-oauth-scopes": "chat:write,files:write,im:write"})

    def named(self, method):
        return [body for name, body in self.calls if name == method]

    def act(self, action, user="U0ADMIN01", envelope="e1", typed=None, message=None, channel="D0DM00001"):
        payload = {"type": "block_actions", "user": {"id": user, "username": "ada"},
                   "container": {"message_ts": message or self.last_ts(), "channel_id": channel},
                   "response_url": HOOK, "actions": [action]}
        if typed is not None:
            payload["state"] = {"values": {"hg_answer": {"hg_answer_text": {"value": typed}}}}
        self.connections[-1].send(json.dumps(
            {"type": "interactive", "envelope_id": envelope, "payload": payload}))

    def last_ts(self):
        return f"1734567890.{self.count:06d}"

    def button(self, label):
        for block in self.named("chat.postMessage")[-1]["blocks"]:
            for element in block["elements"] if block["type"] == "actions" else []:
                if element["text"]["text"] == label:
                    return element
        raise AssertionError(label)


def prompt_text(message):
    return "".join(e["text"] for b in message["blocks"] if b["type"] == "rich_text"
                   for part in b["elements"] for e in part["elements"])


def until(check, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture()
def slack_settings(tmp_path):
    return Settings.from_env({
        "HITL_CHANNEL": "slack", "SLACK_BOT_TOKEN": BOT, "SLACK_APP_TOKEN": APP,
        "HITL_ALLOWED_USERS": "U0ADMIN01", "HITL_DB": str(tmp_path / "h.sqlite"),
        "HITL_AUDIT_LOG": str(tmp_path / "a.jsonl"),
    })


@pytest.fixture()
def slack():
    fake = FakeSlack()
    yield fake
    fake.server.shutdown()


@pytest.fixture()
def client(slack, slack_settings):
    http = httpx.Client(transport=httpx.MockTransport(slack.respond))
    made = Client(slack_settings, start=False)
    made.transport.api.close()
    made.transport.api = SlackApi(slack_settings, http)
    with patch.object(made.transport.api, "open_socket_url", return_value=slack.url):
        made.start()
        assert until(lambda: slack.connections)
        yield made
        made.stop()


def test_approve_end_to_end(client, slack):
    request = client.submit("Deploy <!channel> *now*?", timeout=60)
    assert request.chat_id == "D0DM00001"
    message = slack.named("chat.postMessage")[0]
    assert "&lt;!channel&gt;" in message["text"] and "<!channel>" not in message["text"]
    assert "\n\nDeploy <!channel> *now*?\n\n" in prompt_text(message)  # raw text, line breaks kept
    stored = client.get(request.id)
    assert stored.message_id == ts_to_id(slack.last_ts()) and id_to_ts(stored.message_id) == slack.last_ts()

    slack.act(slack.button("Approve"))
    decision = client.wait_for(request.id, 5)
    assert decision.approved and decision.actor_id == "U0ADMIN01" and decision.actor_name == "ada"
    assert until(lambda: slack.acks == ["e1"] and slack.named("chat.update"))
    update = slack.named("chat.update")[0]
    assert "Approved by ada" in update["text"]
    assert not [b for b in update["blocks"] if b["type"] == "actions"]
    assert client.store.verify_chain()


def test_only_the_allowed_user_in_the_right_place_decides(client, slack):
    request = client.submit("Deploy?", timeout=60)
    approve = slack.button("Approve")
    slack.act(approve, user="U0INTRUDE", envelope="e1")
    slack.act(approve, channel="C0OTHER01", envelope="e2")
    slack.act(approve, message="1734567890.999999", envelope="e3")
    slack.act({**approve, "value": approve["value"][:-1] + ("1" if approve["value"].endswith("0") else "0")}, envelope="e4")
    slack.act({"action_id": "hg_link_0"}, envelope="e5")
    assert until(lambda: len(slack.acks) == 5)
    assert client.get(request.id).status is Status.OPEN
    assert "not allowed" in slack.named("notice")[0]["text"]
    assert slack.named("notice")[0]["response_type"] == "ephemeral"


def test_replayed_envelope_and_second_tap(client, slack):
    request = client.submit("Deploy?", timeout=60)
    deny, approve = slack.button("Deny"), slack.button("Approve")
    slack.act(deny, envelope="e1")
    slack.act(deny, envelope="e1")
    slack.act(approve, envelope="e2")
    assert until(lambda: len(slack.acks) == 3)
    assert client.get(request.id).decision.option == "deny"
    assert until(lambda: any("Already recorded" in n["text"] for n in slack.named("notice")))


def test_two_tap_confirmation(client, slack):
    request = client.submit("Drop?", [Option("approve", "Drop", confirm=True), Option("deny", "Keep")], timeout=60)
    slack.act(slack.button("Drop"), envelope="e1")
    assert until(lambda: slack.named("notice")) and "again" in slack.named("notice")[0]["text"]
    assert client.get(request.id).status is Status.OPEN
    slack.act(slack.button("Drop"), envelope="e2")
    assert client.wait_for(request.id, 5).approved


def test_typed_answer(client, slack):
    request = client.submit("Score?", input_type="rating", timeout=60)
    blocks = slack.named("chat.postMessage")[0]["blocks"]
    assert any(b["type"] == "input" for b in blocks)
    text = prompt_text(slack.named("chat.postMessage")[0])
    assert "Use the box below" in text and "Reply to this message" not in text
    send = slack.button("Send answer")
    slack.act(send, typed="9", envelope="e1")
    slack.act(send, typed=None, envelope="e2")
    assert until(lambda: slack.named("notice")) and client.get(request.id).status is Status.OPEN
    slack.act(send, typed="4", envelope="e3")
    assert client.wait_for(request.id, 5).value == "4"
    assert until(lambda: slack.named("chat.update"))


def test_unsaved_decision_is_not_acknowledged(client, slack):
    request = client.submit("Deploy?", timeout=60)
    with patch.object(client.store, "decide", side_effect=OSError("disk")) as decide:
        slack.act(slack.button("Approve"), envelope="e1")
        assert until(lambda: decide.called)
        time.sleep(0.1)
        assert not slack.acks and client.get(request.id).status is Status.OPEN
    slack.act(slack.button("Approve"), envelope="e2")
    assert client.wait_for(request.id, 5).approved


@pytest.mark.parametrize("ending", ["refresh", "drop", "garbage"])
def test_listener_recovers(client, slack, ending):
    request = client.submit("Deploy?", timeout=60)
    first = slack.connections[-1]
    if ending == "refresh":
        first.send(json.dumps({"type": "disconnect", "reason": "refresh_requested"}))
    elif ending == "drop":
        first.close()
    else:
        first.send("not json")
    if ending != "garbage":
        assert until(lambda: len(slack.connections) == 2)
    slack.act(slack.button("Approve"))
    assert client.wait_for(request.id, 5).approved


def test_files_are_shared_before_the_prompt(client, slack, tmp_path):
    video, notes = tmp_path / "final.mp4", tmp_path / "notes.txt"
    video.write_bytes(b"video")
    notes.write_bytes(b"notes")
    client.submit("Publish?", files=[video, notes], timeout=60)
    order = [name for name, _ in slack.calls if name in ("bytes", "files.completeUploadExternal", "chat.postMessage")]
    assert order == ["bytes", "bytes", "files.completeUploadExternal", "chat.postMessage", "chat.postMessage"]
    assert slack.named("bytes") == [b"video", b"notes"]
    # Sharing by channel happens in the background and can land after the prompt.
    assert "channel_id" not in slack.named("files.completeUploadExternal")[0]
    shown, prompt = slack.named("chat.postMessage")
    assert "|final.mp4>" in shown["text"] and "|notes.txt>" in shown["text"] and "blocks" not in shown
    assert "Files sent above" in prompt_text(prompt)


@pytest.mark.parametrize("method", ["files.getUploadURLExternal", "files.completeUploadExternal", "chat.postMessage"])
def test_failed_file_leaves_nothing_to_approve(client, slack, tmp_path, method):
    video = tmp_path / "final.mp4"
    video.write_bytes(b"video")
    slack.replies[method] = httpx.Response(200, json={"ok": False, "error": "not_in_channel"})
    with pytest.raises(ChannelError, match="invite the app"):
        client.submit("Publish?", files=[video], timeout=60)
    assert not any("blocks" in m for m in slack.named("chat.postMessage")) and not client.pending()


def test_unreachable_recipient_stores_nothing(client, slack):
    slack.replies["conversations.open"] = httpx.Response(200, json={"ok": False, "error": "user_not_found"})
    with pytest.raises(ChannelError, match="member ID"):
        client.submit("Deploy?")
    assert not client.pending()


@pytest.mark.parametrize("reply", [
    httpx.Response(502), httpx.Response(200, json={"ok": False, "error": "internal_error"}),
    httpx.Response(200, text="?")])
def test_uncertain_prompt_is_not_resent(client, slack, reply):
    slack.replies["chat.postMessage"] = reply
    with pytest.raises(DeliveryUncertain):
        client.submit("Deploy?")
    assert len(slack.named("chat.postMessage")) == 1 and not client.pending()


def test_rate_limit_is_retried(client, slack):
    first = iter([httpx.Response(429, headers={"retry-after": "1"})])

    def reply():
        return next(first, httpx.Response(200, json={"ok": True, "channel": "D0DM00001", "ts": "1734567890.000050"}))

    slack.replies["chat.postMessage"] = reply
    with patch("hitlgate.channels.slack.api.time.sleep") as sleep:
        client.submit("Deploy?")
    sleep.assert_called_once_with(1)


def test_expiry_and_cancel_remove_the_buttons(client, slack):
    expired = client.ask("Deploy?", timeout=0.3)
    assert expired.status is Status.EXPIRED
    client.cancel(client.submit("Deploy?", timeout=60).id)
    assert until(lambda: {"Expired with no answer. Denied by timeout.", "Cancelled."}
                 <= {u["text"] for u in slack.named("chat.update")})


def test_long_prompt_is_whole_and_oversized_is_deny_only(client, slack):
    client.submit("x " * 1800, timeout=60)
    assert ("x " * 1800).strip() in prompt_text(slack.named("chat.postMessage")[0])
    client.submit("x " * 3000, timeout=60)
    buttons = [e["text"]["text"] for b in slack.named("chat.postMessage")[1]["blocks"]
               if b["type"] == "actions" for e in b["elements"]]
    assert buttons == ["Deny"]


def test_databases_are_not_shared_between_channels(settings, slack_settings):
    from hitlgate.channels.telegram import TelegramChannel

    store = Store(slack_settings.db_path)
    SlackChannel(slack_settings, store)
    with pytest.raises(ConfigError, match="different Telegram bot"):
        TelegramChannel(settings, store)
    other = Store(settings.db_path)
    TelegramChannel(settings, other)
    with pytest.raises(ConfigError, match="separate HITL_DB"):
        SlackChannel(slack_settings, other)
    SlackChannel(slack_settings, MemoryStore())


@pytest.mark.parametrize("change,message", [
    ({"HITL_CHANNEL": "fax"}, "telegram or slack"), ({"HITL_ALLOWED_USERS": "111"}, "member IDs"),
    ({"HITL_CHAT_ID": "#general"}, "channel or member ID")])
def test_bad_slack_settings(change, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({"HITL_CHANNEL": "slack", "SLACK_BOT_TOKEN": BOT, "SLACK_APP_TOKEN": APP, **change})


def test_channel_guards(slack_settings, settings):
    for broken in (replace(slack_settings, app_token=""), replace(slack_settings, bot_token="xoxp-nope"), settings):
        with pytest.raises(ConfigError):
            broken.require_slack()
    with pytest.raises(ConfigError, match="for Telegram"):
        slack_settings.require_telegram()


def test_tokens_and_one_time_urls_are_redacted():
    from hitlgate.core.logs import redact_text

    text = redact_text(f"{BOT} {APP} {HOOK} https://files.slack.com/upload/v1/abc wss://x.slack.com/link/?ticket=abc-1&y=2")
    assert not any(s in text for s in (BOT, APP, "actions/T1", "v1/abc", "abc-1")) and "y=2" in text


def test_doctor_reports_slack_problems(slack, slack_settings):
    from hitlgate import doctor

    real = httpx.Client
    with patch("hitlgate.channels.slack.api.httpx.Client",
               lambda **k: real(transport=httpx.MockTransport(slack.respond))):
        slack.replies["apps.connections.open"] = httpx.Response(200, json={"ok": True, "url": "wss://x/?ticket=1"})
        report = doctor(slack_settings)
        assert report.ready, report
        slack.replies["auth.test"] = httpx.Response(200, json={"ok": True}, headers={"x-oauth-scopes": "chat:write"})
        report = doctor(slack_settings)
        assert not report.ready and any("files:write, im:write" in c.message for c in report.checks)
    assert not doctor(replace(slack_settings, app_token="")).ready
    assert not doctor(slack_settings, mode="webhook").ready


def test_cli_chat_argument(slack_settings, settings):
    from hitlgate.cli import _check_chat, _parser

    parse = _parser().parse_args
    assert parse(["send", "x", "--chat", "-100123"]).chat == -100123
    slack_args = parse(["send", "x", "--chat", "C012AB3CD"])
    _check_chat(slack_args, slack_settings)
    with pytest.raises(ConfigError, match="does not match"):
        _check_chat(slack_args, settings)
    with pytest.raises(SystemExit):
        parse(["send", "x", "--chat", "#general"])


def test_slack_database_bound_to_bot_token(slack_settings):
    from hitlgate import doctor

    store = Store(slack_settings.db_path)
    SlackChannel(slack_settings, store).close_api()
    assert BOT not in store.get_meta("telegram_bot_id")
    other = replace(slack_settings, bot_token=BOT + "2")
    with pytest.raises(ConfigError, match="separate HITL_DB"):
        SlackChannel(other, store)
    with patch("hitlgate.doctor._slack", return_value=[]):
        assert doctor(slack_settings).ready
        assert not doctor(other).ready


def test_cli_listener_failure_prevents_slack_prompt(slack_settings):
    from hitlgate.cli import _ask, _parser

    args = _parser().parse_args(["ask", "Deploy?"])
    with patch.object(Client, "start", side_effect=ConfigError("socket unavailable")), \
            patch.object(Client, "submit") as submit:
        with pytest.raises(ConfigError, match="socket unavailable"):
            _ask(args, slack_settings)
        submit.assert_not_called()


def test_slack_preserves_literal_reply_instruction(client, slack):
    prompt = "Send the phrase 'Reply to this message with OK'?"
    client.submit(prompt)
    assert prompt in prompt_text(slack.named("chat.postMessage")[0])


def test_bad_timestamp_fails_closed(client, slack):
    slack.replies["chat.postMessage"] = httpx.Response(
        200, json={"ok": True, "channel": "D0DM00001", "ts": "invalid"})
    with pytest.raises(DeliveryUncertain):
        client.submit("Deploy?")
    assert not client.pending()
