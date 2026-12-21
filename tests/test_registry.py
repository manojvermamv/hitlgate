"""Offline profile selection, persistence and bot isolation."""
import json
import os
from pathlib import Path

import pytest

from hitlgate import BotApi, BotRegistry, ConfigError, Settings
from hitlgate.cli import main


def token(number):
    return str(number) + ":" + "X" * 32


def profile(number, **kwargs):
    return dict(bot_id=number, token_env="BOT_" + str(number), allowed_users=[111],
                mode="polling") | kwargs


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("HITL_BOT", raising=False)
    monkeypatch.setenv("HITL_HOME", str(tmp_path / "home"))
    for number in (111111, 222222, 333333):
        monkeypatch.setenv(f"BOT_{number}", token(number))
    bots = BotRegistry.load()
    bots.save("prod", profile(111111))
    bots.save("dev", profile(222222))
    return BotRegistry.load()


@pytest.fixture(autouse=True)
def telegram(monkeypatch):
    calls = []

    def call(self, method, payload=None, timeout=None):
        number = int(self.settings.bot_token.split(":")[0])
        calls.append((number, method))
        return {"getMe": {"id": number, "is_bot": True}, "getChat": {"id": 111, "type": "private"},
                "getWebhookInfo": {"url": ""}, "sendMessage": {"message_id": 42}}[method]

    monkeypatch.setattr(BotApi, "call", call)
    return calls


def test_select(registry, monkeypatch, telegram, capsys):
    Path(".env.local").write_text("HITL_API_BASE=https://wrong\nHITL_BOT=dev\n")
    a, b = registry.settings("prod"), registry.settings("dev")
    assert a.db_path != b.db_path and a.audit_path != b.audit_path and a.secret != b.secret
    assert a.db_path.is_absolute() and a.api_base == Settings().api_base
    with pytest.raises(ConfigError):
        registry.settings("missing")
    assert main(["--bot", "unknown", "pending"]) == 2
    assert main(["--bot", "prod", "--db", "override", "pending"]) == 2
    assert main(["bot", "list"]) == 0 and not telegram
    monkeypatch.setenv("HITL_BOT", "dev")
    assert Settings.from_env() == b
    assert main(["--bot", "prod", "doctor"]) == 0
    assert {n for n, _ in telegram} == {111111}
    assert main(["doctor"]) == 0
    assert telegram[-1][0] == 222222
    assert token(111111) not in capsys.readouterr().out


def test_safety(registry, monkeypatch):
    for name, item in [("alias", profile(111111)), ("../bad", profile(333333)),
                       ("prod", profile(333333)), ("bad", profile(333333, db_path="dev"))]:
        with pytest.raises(ConfigError):
            registry.save(name, item)
    stale = BotRegistry.load()
    registry.save("other", profile(333333))
    with pytest.raises(ConfigError):
        stale.remove("dev")
    monkeypatch.setenv("BOT_111111", token(333333))
    with pytest.raises(ConfigError):
        registry.settings("prod")
    assert registry.settings("dev").bot_token == token(222222)


def test_doctor_all(registry, monkeypatch, capsys):
    monkeypatch.delenv("BOT_111111")
    assert main(["doctor", "--all", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["bots"]["dev"]["ready"] and not data["bots"]["prod"]["ready"]
    assert main(["--bot", "prod", "pending"]) == 0
    assert main(["--bot", "prod", "doctor", "--mode", "local"]) == 0


def test_wizard(registry, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["111", "", "", "y", "", "", "", "y", "other"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["bot", "add", "other", "--token-env", "BOT_333333"]) == 0
    assert main(["bot", "edit", "other"]) == 0
    assert main(["--bot", "other", "pending"]) == 0
    path = BotRegistry.load().settings("other").db_path
    assert main(["bot", "remove", "other"]) == 0
    assert path.exists() and "other" not in BotRegistry.load().names
    assert token(333333) not in capsys.readouterr().out
    assert not Path(".env.local").exists()


def test_three_bots_same_ids_and_restart(registry, monkeypatch):
    from queue import Empty, Queue
    from contextlib import ExitStack
    from conftest import wait_until
    from hitlgate import Client
    from hitlgate.channels.telegram.polling import OFFSET_KEY
    from test_update_handler import reply_update

    registry.save("third", profile(333333))
    queues = {name: Queue() for name in registry.names}
    buttons = {}

    def call(self, method, payload=None, timeout=None):
        name = self.settings.bot_name
        if method == "getWebhookInfo":
            return {"url": ""}
        if method == "getUpdates":
            try:
                return [queues[name].get(timeout=.02)]
            except Empty:
                return []
        if method == "sendMessage":
            buttons[name] = payload["reply_markup"]
            return {"message_id": 55}
        return True

    monkeypatch.setattr(BotApi, "call", call)
    with ExitStack() as stack:
        clients = {n: stack.enter_context(Client(registry.settings(n))) for n in registry.names}
        requests = {n: c.submit("Same?", idempotency_key="1", source="job",
                                input_type="text" if n == "third" else None)
                    for n, c in clients.items()}
        assert len({r.id for r in requests.values()}) == 3
        with pytest.raises(ConfigError, match="busy"):
            Client(registry.settings("prod"))
        clients["third"].stop()
        for name, index in [("prod", 0), ("dev", 1)]:
            data = buttons[name]["inline_keyboard"][index][0]["callback_data"]
            queues[name].put({"update_id": 10, "callback_query": {"id": "cb", "data": data,
                              "from": {"id": 111}, "message": {"chat": {"id": 111}, "message_id": 55}}})
        queues["third"].put(reply_update("OK", update_id=10))
        clients["third"] = stack.enter_context(Client(registry.settings("third")))
        assert wait_until(lambda: all(c.store.get_meta(OFFSET_KEY) == "11" for c in clients.values()))
        assert clients["prod"].wait_for(requests["prod"].id).approved
        assert clients["dev"].wait_for(requests["dev"].id).option == "deny"
        assert clients["third"].wait_for(requests["third"].id).value == "OK"
        for n, c in clients.items():
            assert c.store.verify_chain()
            assert all(c.get(r.id) is None for other, r in requests.items() if other != n)


def test_webhook_blocks_poll_before_send(registry, monkeypatch):
    methods = []

    def call(self, method, *args, **kwargs):
        methods.append(method)
        return {"url": "https://webhook"}

    monkeypatch.setattr(BotApi, "call", call)
    assert main(["--bot", "prod", "ask", "Deploy?", "--timeout", ".01"]) == 2
    assert methods == ["getWebhookInfo"]


def test_serve_all_bad_token_does_not_stop_healthy_bot(registry, monkeypatch, capsys):
    import hitlgate.cli as cli
    from hitlgate import Client

    monkeypatch.delenv("BOT_111111")
    started, stopped = [], []
    monkeypatch.setattr(Client, "start", lambda self: started.append(self.settings.bot_name))
    monkeypatch.setattr(Client, "stop", lambda self: stopped.append(self.settings.bot_name))
    monkeypatch.setattr(cli, "_wait_for_stop", lambda: None)
    assert main(["serve", "--all"]) != 0
    assert started == stopped == ["dev"]
    assert "prod" in capsys.readouterr().err


def test_webhook_profiles_and_cli_jobs(registry, monkeypatch, capsys):
    from hitlgate.serverless.asgi import build_webhook
    from hitlgate.channels.telegram.parse import SECRET_HEADER
    from test_update_handler import reply_update
    from hitlgate.core.store import Store

    with pytest.raises(ConfigError):
        build_webhook(registry.settings("prod"))
    ids = {}
    for name, number in [("prod", 111111), ("dev", 222222)]:
        registry.save(name, profile(number, mode="webhook", public_url=f"https://{name}/telegram/webhook"))
        monkeypatch.setenv("HITL_BOT", name)
        assert main(["ask", "Answer?", "--text", "--submit", "--idem", "build"]) == 0
        ids[name] = capsys.readouterr().out.strip()
    assert ids["prod"] != ids["dev"]
    assert main(["--bot", "dev", "get", ids["prod"]]) == 2
    for name in ids:
        monkeypatch.setenv("HITL_BOT", name)
        hook = build_webhook()
        other = registry.settings("dev" if name == "prod" else "prod")
        assert hook.check_secret({SECRET_HEADER: other.webhook_secret}) == 403
        assert hook.check_secret({SECRET_HEADER: hook.settings.webhook_secret}) == 0
        update = reply_update(name)
        update["message"]["reply_to_message"]["message_id"] = 42
        assert hook.handle(update)[0] == hook.handle(update)[0] == 200
        assert Store(hook.settings.db_path).get(ids[name]).decision.value == name
        assert main(["wait", ids[name], "--timeout", ".1"]) == 0
        assert "answered_text" in hook.settings.audit_path.read_text()
        hook.channel.close_api()


def test_explicit_mode_and_no_secret_output(registry, monkeypatch, capsys):
    methods = []
    def call(self, method, *args, **kwargs):
        methods.append(method)
        return True
    monkeypatch.setattr(BotApi, "call", call)
    url = "https://private.example/telegram/webhook"
    args = ["--bot", "dev", "telegram", "mode", "webhook", "--url", url]
    assert main(args) == 2
    assert not methods
    registry.save("dev", profile(222222, mode="webhook", public_url=url))
    assert main(args) == 0 and methods == ["setWebhook"]
    out = capsys.readouterr().out
    assert registry.settings("dev").webhook_secret not in out and url not in out


def test_no_mode_change_or_registry_edit_while_polling(registry, telegram):
    from hitlgate.registry import exclusive
    with exclusive(registry.settings("prod").db_path.parent / "polling.lock"):
        assert main(["--bot", "prod", "telegram", "mode", "polling"]) == 2
        with pytest.raises(ConfigError):
            registry.remove("prod")
    assert not telegram


def test_registry_file_safety(registry, monkeypatch, capsys):
    from hitlgate import doctor
    home = registry.home
    monkeypatch.setenv("HITL_BOT", "prod")
    monkeypatch.delenv("BOT_111111")
    assert doctor(mode="local").ready
    assert not doctor().ready
    path = registry.path
    raw = path.read_text()
    path.write_text(raw + "\n[bots.prod]\n")
    assert main(["doctor", "--all", "--json"]) == 2
    assert not json.loads(capsys.readouterr().out)["ready"]
    path.write_text(raw)
    db, _ = registry.paths("prod")
    db.symlink_to(registry.paths("dev")[0])
    assert main(["--bot", "prod", "pending"]) == 2
    assert main(["--bot", "dev", "pending"]) == 0


def test_hidden_token_and_identity_check(registry, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("getpass.getpass", lambda prompt: token(333333))
    answers = iter(["111", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["bot", "add", "third"]) == 0
    assert main(["bot", "list"]) == 0
    assert token(333333) not in capsys.readouterr().out
    assert token(333333) not in repr(BotRegistry.load().settings("third"))
    if os.name == "posix":
        assert registry.path.stat().st_mode & 0o077 == 0
    monkeypatch.setattr(BotApi, "call", lambda *a, **kw: {"id": 999999, "is_bot": True})
    assert main(["--bot", "third", "doctor"]) == 1


def test_async_clients_isolated(registry, monkeypatch):
    import asyncio
    from hitlgate import AsyncClient

    async def run():
        a, b = (AsyncClient(registry.settings(n)) for n in ("dev", "prod"))
        try:
            x, y = await asyncio.gather(a.submit("A"), b.submit("B"))
            assert (await a.wait_for(y.id, .01)).reason == "missing"
            assert (await b.wait_for(x.id, .01)).reason == "missing"
        finally:
            await asyncio.gather(a.stop(), b.stop())

    asyncio.run(run())


def test_block_conflicting_webhook_destinations(registry):
    url = "https://one.example/telegram/webhook"
    registry.save("prod", profile(111111, mode="webhook", public_url=url))
    with pytest.raises(ConfigError):
        registry.save("dev", profile(222222, mode="webhook", public_url=url))


def test_do_not_fall_back_to_local_when_profile_selection_is_empty(registry, monkeypatch):
    monkeypatch.setenv("HITL_BOT", "")
    assert main(["pending"]) == 2
    assert not Path("data").exists()
    assert main(["--bot", "dev", "doctor", "--setup", "--mode", "local"]) == 2


def test_legacy_serve_respects_existing_webhook(registry, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", token(111111))
    monkeypatch.setenv("HITL_ALLOWED_USERS", "111")
    calls = []
    def call(self, method, **kwargs):
        calls.append(method)
        assert method == "getWebhookInfo"
        return {"url": "https://active"}
    monkeypatch.setattr(BotApi, "call", call)
    assert main(["serve"]) == 2
    assert calls == ["getWebhookInfo"]


def test_named_jobs_never_start_extra_poller(registry, telegram, capsys):
    assert main(["--bot", "prod", "send", "Status"]) == 0
    assert telegram == [(111111, "sendMessage")]
    capsys.readouterr()
    for name in registry.names:
        flags = ["--bot", name]
        assert main([*flags, "ask", "Question?", "--submit"]) == 0
        request_id = capsys.readouterr().out.strip()
        assert main([*flags, "cancel", request_id]) == 0
        assert main([*flags, "verify-chain"]) == 0
        assert main([*flags, "wait", request_id]) == 5
        capsys.readouterr()
    assert {method for _, method in telegram} == {"sendMessage"}


def test_python_setup_and_job_hints_use_selected_profile(registry, monkeypatch, capsys):
    from hitlgate import setup
    monkeypatch.setenv("HITL_BOT", "prod")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["111", "", "", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt: pytest.fail("expected registered token"))
    assert setup().ready
    assert not Path(".env.local").exists()
    capsys.readouterr()
    assert main(["ask", "Job?", "--submit"]) == 0
    request_id = capsys.readouterr().out.strip()
    assert main(["wait", request_id, "--timeout", "0"]) == 4
    assert "hitl --bot prod get " in capsys.readouterr().err


def test_old_token_rotated_same_identity(registry, monkeypatch):
    first = registry.settings("prod")
    monkeypatch.setenv("BOT_111111", token(111111).replace("X", "Y"))
    rotated = registry.settings("prod")
    assert first.db_path == rotated.db_path and first.audit_path == rotated.audit_path
    assert first.secret != rotated.secret and first.webhook_secret != rotated.webhook_secret


def test_standard_directories_and_toml(tmp_path, monkeypatch):
    import tomllib
    monkeypatch.delenv("HITL_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "old"))
    monkeypatch.setenv("BOT_111111", token(111111))
    if os.name != "posix" or __import__("sys").platform == "darwin":
        pytest.skip("XDG paths")
    registry = BotRegistry.load()
    registry.save("prod", profile(111111))
    file = tmp_path / "config/hitlgate/bots.toml"
    assert tomllib.loads(file.read_text())["bots"]["prod"]["token_env"] == "BOT_111111"
    assert token(111111) not in file.read_text()
    assert BotRegistry.load().settings("prod").db_path == tmp_path / "state/hitlgate/111111/hitl.sqlite"


def test_list_and_summary(registry, monkeypatch, telegram, capsys):
    monkeypatch.delenv("BOT_111111")
    assert main(["bot", "list"]) == 0
    listing = capsys.readouterr().out
    assert "configured" in listing and "needs setup" in listing and not telegram
    assert main(["doctor", "--all"]) == 2
    assert "1 healthy" in capsys.readouterr().out
    assert main(["doctor", "--all", "--json"]) == 2
    data = json.loads(capsys.readouterr().out)
    assert data["healthy"] == data["failed"] == 1


def test_setup_interactive_webhook_choice(registry, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["111", "", "webhook", "https://example.org/telegram/third", "y"])

    def answer(prompt):
        if prompt.startswith("Save"):
            assert "Telegram accepted" in capsys.readouterr().out
        return next(answers)

    monkeypatch.setattr("builtins.input", answer)
    assert main(["bot", "add", "third", "--token-env", "BOT_333333"]) == 1
    assert BotRegistry.load().settings("third").bot_mode == "webhook"


@pytest.mark.parametrize("adapter", ["asgi", "lambda", "vercel"])
def test_named_routes_only_accept_selected_bot(registry, monkeypatch, adapter):
    from hitlgate.channels.telegram.parse import SECRET_HEADER
    from hitlgate.serverless import asgi, aws_lambda, vercel
    from test_webhook import _call
    from test_update_handler import make_store_request, reply_update

    registry.save("prod", profile(111111, mode="webhook", public_url="https://host/telegram/prod"))
    hook = asgi.build_webhook(registry.settings("prod"))
    req, _ = make_store_request(hook.store, options=(), input_type="text")
    body = json.dumps(reply_update("OK")).encode()
    monkeypatch.setattr(aws_lambda, "_webhook", hook)
    monkeypatch.setattr(vercel, "_webhook", hook)

    def send(path, secret):
        headers = {SECRET_HEADER: secret}
        if adapter == "asgi":
            return _call(asgi.App(hook), method="POST", path=path, headers=headers, body=body)[0]
        if adapter == "lambda":
            return aws_lambda.handler(dict(rawPath=path, headers=headers, body=body))["statusCode"]
        return vercel.handle("POST", headers, body, path)[0]
    try:
        assert send("/telegram/dev", hook.settings.webhook_secret) == 404
        assert send("/telegram/prod", registry.settings("dev").webhook_secret) == 403
        assert send("/telegram/prod", hook.settings.webhook_secret) == 200
        assert hook.store.get(req.id).decision.value == "OK"
    finally:
        hook.channel.close_api()


def test_existing_json_keeps_its_directory_and_identity(registry):
    home = registry.home
    registry.path.unlink()
    old = home / "bots.json"
    old.write_text(json.dumps({"prod": profile(111111)}))
    loaded = BotRegistry.load()
    assert loaded.path == old
    assert loaded.settings("prod").db_path == home / "111111/hitl.sqlite"
    loaded.save("dev", profile(222222))
    assert BotRegistry.load().names == ["dev", "prod"]
    assert not (home / "bots.toml").exists()


def test_async_approval_example(registry, monkeypatch):
    import asyncio
    import time
    from hitlgate import AsyncClient

    responses = {}

    def call(self, method, payload=None, timeout=None):
        name = self.settings.bot_name
        if method == "getWebhookInfo":
            return {"url": ""}
        if method == "sendMessage":
            index = 0 if name == "prod" else 1
            responses[name] = payload["reply_markup"]["inline_keyboard"][index][0]["callback_data"]
            return {"message_id": 55}
        if method == "getUpdates":
            time.sleep(.02)
            data = responses.pop(name, None)
            if not data:
                return []
            return [{"update_id": 123, "callback_query": {"id": "cb", "data": data,
                     "from": {"id": 111}, "message": {"chat": {"id": 111}, "message_id": 55}}}]
        return True

    monkeypatch.setattr(BotApi, "call", call)

    async def run():
        async with AsyncClient(registry.settings("prod")) as prod, AsyncClient(registry.settings("dev")) as dev:
            return await asyncio.gather(prod.ask("Deploy?", timeout=3), dev.ask("Reset?", timeout=3))

    prod, dev = asyncio.run(run())
    assert prod.approved and dev.option == "deny"


def test_cli_ci_profile_jobs_and_status(registry, monkeypatch, capsys):
    from test_update_handler import reply_update
    from hitlgate.core.update import handle_update
    from hitlgate.core.store import Store
    monkeypatch.setenv("HITL_BOT", "prod")
    assert main(["doctor", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"]
    assert main(["ask", "Explain?", "--text", "--submit"]) == 0
    request_id = capsys.readouterr().out.strip()
    assert main(["pending", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == request_id
    assert main(["get", request_id, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == request_id
    event = reply_update("ready")
    event["message"]["reply_to_message"]["message_id"] = 42
    settings = registry.settings("prod")
    handle_update(event, store=Store(settings.db_path), settings=settings)
    assert main(["wait", request_id, "--timeout", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["value"] == "ready"


def test_diagnostics_cannot_redirect_to_default_bot(registry, capsys):
    registry.save("prod", profile(111111, mode="webhook", public_url="https://host/telegram/prod"))
    assert main(["--bot", "prod", "doctor"]) == 1
    assert "hitl --bot prod telegram mode webhook" in capsys.readouterr().out
    assert main(["--bot", "prod", "doctor", "--mode", "polling"]) == 2


def test_ambiguous_registries_do_not_silently_switch_bots(registry):
    (registry.home / "bots.json").write_text("{}")
    with pytest.raises(ConfigError):
        BotRegistry.load()
