"""Exercise installed SDK transports offline. No user login, Telegram server or model."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from importlib.resources import files
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import claude_agent_sdk as sdk
import pytest
from telegram import Bot
from telegram.request import BaseRequest

from yia import lifecycle
from yia.backends.claude import ClaudeBackend
from yia.backends.codex import CodexBackend
from yia.core.models import ExecutionProfile, ProviderUnavailable, TurnInterrupted
from yia.storage.sqlite import SQLite


class LocalBot(BaseRequest):
    read_timeout = 1

    def __init__(self, stop):
        self.stop = stop
        self.calls = []
        self.sent = asyncio.Event()

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        params = request_data.parameters if request_data else {}
        self.calls.append((endpoint, params))
        person = {"id": 100, "first_name": "local", "is_bot": False}
        msg = {
            "message_id": 3,
            "date": 100,
            "chat": {"id": 100, "type": "private"},
            "text": "hello",
            "from": person,
        }
        if endpoint == "getMe":
            result = {"id": 22, "is_bot": True, "first_name": "test", "username": "fake_bot"}
        elif endpoint == "getUpdates":
            if params.get("offset") is None:
                result = [{"update_id": 77, "message": msg}]
            else:
                assert params["offset"] == 78
                await self.sent.wait()
                self.stop.set()
                result = []
        elif endpoint == "sendMessage":
            self.sent.set()
            result = {**msg, "text": params["text"]}
        else:
            raise AssertionError(endpoint)
        return 200, json.dumps({"ok": True, "result": result}).encode()


async def test_real_telegram_poll_and_delivery(app):
    stop = asyncio.Event()
    request = LocalBot(stop)
    app.ui.bot = Bot("123:local", request=request, get_updates_request=request)
    assert await asyncio.wait_for(app.ui.poll(stop), 3) == 0
    sends = [params for endpoint, params in request.calls if endpoint == "sendMessage"]
    assert len(sends) == 1 and sends[0]["text"] == "answer hello"
    assert sends[0]["chat_id"] == 100
    assert not app.ui.tasks and app.store.get(app.route).thread_id == "codex-1"


class LocalClaude(sdk.Transport):
    def __init__(self):
        self.responses = asyncio.Queue()
        self.seen = []

    async def connect(self):
        pass

    async def close(self):
        await self.responses.put(None)

    async def end_input(self):
        pass

    def is_ready(self):
        return True

    async def write(self, data):
        for line in data.splitlines():
            msg = json.loads(line)
            self.seen.append(msg["type"])
            if msg["type"] == "control_request":
                await self.responses.put(
                    {
                        "type": "control_response",
                        "response": {
                            "subtype": "success",
                            "request_id": msg["request_id"],
                            "response": {"totalTokens": 90, "maxTokens": 200, "categories": []},
                        },
                    }
                )
            if msg["type"] == "user":
                await self.responses.put(
                    {
                        "type": "result",
                        "duration_ms": 5,
                        "duration_api_ms": 1,
                        "is_error": False,
                        "num_turns": 1,
                        "subtype": "success",
                        "result": "ok",
                        "session_id": "real-session",
                        "usage": {"input_tokens": 7, "output_tokens": 1},
                    }
                )

    async def read_messages(self):
        while message := await self.responses.get():
            yield message


async def test_installed_claude_transport(app):
    transport = LocalClaude()

    def factory(options):
        return sdk.ClaudeSDKClient(options=options, transport=transport)

    backend = ClaudeBackend("base", client_factory=factory)
    async with asyncio.timeout(8):
        outcome = await backend.run_turn(
            "pending-test", "hi", developer_instructions="x", profile=app.route.profile
        )
    assert "user" in transport.seen
    assert (outcome.text, outcome.thread_id, outcome.occupancy) == ("ok", "real-session", 0.45)


async def test_codex_local_app_server_unauthed_profiles(tmp_path, monkeypatch):
    # Only start empty local threads. Deliberately never send turn/start to a provider.
    for key in tuple(os.environ):
        if key not in {"PATH", "LANG", "TMPDIR", "SYSTEMROOT"}:
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('model = "gpt-5.5"\n')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    backend = CodexBackend("base", tmp_path)
    try:
        async with asyncio.timeout(15):
            with pytest.raises(ProviderUnavailable):
                await backend.start()
            catalog = await backend.list_models()
            assert any(model.efforts for model in catalog)
            assert await backend.thread_model(None) == "gpt-5.5"
            assert not backend.cache
            for lane in ("chat", "work", "scheduled"):
                profile = ExecutionProfile(
                    lane,
                    tmp_path,
                    lane == "work",
                    "disabled",
                    lane == "work",
                    ephemeral=lane == "scheduled",
                )
                thread = await backend.create_thread(
                    developer_instructions="offline", profile=profile
                )
                assert thread in backend.cache
                if lane == "chat":
                    assert await backend.thread_model(thread)
    finally:
        await backend.close()


async def test_codex_usage_status_and_interrupt(app):
    thread = AsyncMock()
    thread.id = "tid"
    handle = thread.turn.return_value
    client = AsyncMock()
    client.thread_start.return_value = thread
    backend = CodexBackend("base", app.tmp_path, client=client)
    options = {"profile": app.route.profile, "developer_instructions": "facts"}
    tid = await backend.create_thread(**options)
    for n in (1, 2):
        counts = NS(input_tokens=n * 90, cached_input_tokens=n * 30, output_tokens=n * 5)
        usage = NS(
            last=NS(input_tokens=70, cached_input_tokens=20, output_tokens=2),
            total=counts,
            model_context_window=100,
        )
        handle.run.return_value = NS(status="completed", usage=usage, final_response="answer")
        outcome = await backend.run_turn(tid, "prompt", **options)
        assert (outcome.input_tokens, outcome.cached_input_tokens, outcome.occupancy) == (
            90,
            30,
            0.7,
        )
    handle.run.return_value = NS(status="interrupted")
    with pytest.raises(TurnInterrupted):
        await backend.run_turn(tid, "x", **options)
    handle.run.side_effect = RuntimeError("429 rate limit")
    with pytest.raises(ProviderUnavailable):
        await backend.run_turn(tid, "x", **options)


def test_upgrade_preserves_thread_and_facts(tmp_path):
    path = tmp_path / "test.db"
    db = sqlite3.connect(path)
    db.executescript(files("yia.storage").joinpath("001.sql").read_text())
    db.execute("PRAGMA user_version=1")
    db.execute(
        "INSERT INTO sessions VALUES('codex','telegram','100','owner','abc','chat','/tmp','hash','t','t')"
    )
    db.execute("INSERT INTO facts VALUES(1,'owner','tea','operator','t')")
    db.commit()
    db.close()
    store = SQLite(path)
    assert store.db.execute("SELECT thread_id FROM sessions").fetchone()[0] == "abc"
    assert store.facts("owner") == [(1, "tea")]
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == 4
    store.close()


def test_daemon_lock_is_inherited(app, monkeypatch):
    # Replace only the child command, keeping Popen, flock, descriptors and signals real.
    original = subprocess.Popen
    children = []

    def launch(argv, **kwargs):
        script = "from yia.lifecycle import inherit_or_acquire; import time; lock=inherit_or_acquire(); time.sleep(10)"
        child = original([sys.executable, "-c", script], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(lifecycle.subprocess, "Popen", launch)
    try:
        assert lifecycle.start() == 0
        assert lifecycle.running_pid() == children[0].pid
        assert lifecycle.start() == 1
        assert lifecycle.stop() == 0
        assert lifecycle.running_pid() is None
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=3)


def test_real_cli_exit_code_no_keys(app):
    result = subprocess.run(
        [sys.executable, "-m", "yia", "run"],
        capture_output=True,
        env={**os.environ, **app.env, "CODEX_API_KEY": "must-not-print"},
        timeout=10,
    )
    assert result.returncode == 2 and b"must-not-print" not in result.stdout + result.stderr
