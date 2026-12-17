import asyncio
import logging
import os
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import message
from telegram.error import Conflict

from yia import lifecycle
from yia.backends.codex import CodexBackend, clean
from yia.cli import Masked
from yia.core.service import ConversationService
from yia.settings import BAD_KEYS, Settings
from yia.storage.sqlite import SQLite


async def test_restart_persona_archive_and_privacy(app, caplog):
    caplog.set_level(logging.INFO)
    a = app
    await a.ui.dispatch(message("private prompt"))
    first = a.store.get(a.route)
    a.store.close()
    db = SQLite(a.tmp_path / "data/yia.db")
    svc = ConversationService(db, a.reg, "owner", "edited persona")
    await svc.turn(a.route, "continued")
    assert db.get(a.route).thread_id == first.thread_id
    assert db.get(a.route).persona_hash != first.persona_hash
    assert a.fake.history[-1][2]["developer_instructions"].startswith("edited persona")
    await svc.command(a.route, "new")
    assert db.get(a.route) is None
    await svc.turn(a.route, "fresh")
    second = db.get(a.route)
    assert first.thread_id != second.thread_id
    for expected in (first, second, first):
        await svc.command(a.route, "undo")
        assert db.get(a.route).thread_id == expected.thread_id
        assert db.get(a.route).created_at == expected.created_at
    assert "private prompt" not in str(list(db.db.iterdump())) + caplog.text
    assert "cache_hit=0.125" in caplog.text
    db.close()


async def test_memory(app):
    svc, r = app.service, app.route
    for _ in range(2):
        await svc.command(r, "remember", "likes tea")
    assert await svc.command(r, "memory") == "1. likes tea"
    await svc.command(r, "new")
    await svc.turn(r, "question")
    assert "likes tea" in app.fake.history[-1][2]["developer_instructions"]
    await svc.command(r, "forget", "1")
    await svc.turn(r, "question")
    assert "likes tea" not in app.fake.history[-1][2]["developer_instructions"]


async def test_compact_once_per_episode(app):
    for level, expected in [(80, 0), (85, 1), (95, 1), (50, 1), (78, 1), (90, 2)]:
        app.fake.context = level
        await app.service.turn(app.route, "x")
        assert app.fake.count == expected
    assert "90.0%" in await app.service.command(app.route, "status")
    await app.service.command(app.route, "compact")
    assert app.fake.count == 3


async def test_stop_bypasses_queue_and_other_chats(app, caplog):
    caplog.set_level(logging.INFO)
    dispatch = app.ui.dispatch
    slow = asyncio.create_task(dispatch(message("wait")))
    await asyncio.wait_for(app.fake.started.wait(), 2)
    queued = asyncio.create_task(dispatch(message("later")))
    await asyncio.sleep(0)
    await dispatch(message("other", 101, 101))
    assert len(app.fake.history) == 2
    assert app.fake.history[0][0] != app.fake.history[1][0]
    await dispatch(message("/stop"))
    await asyncio.wait_for(asyncio.gather(slow, queued), 2)
    assert app.fake.history[-1][1] == "later"
    assert "outcome=interrupted" in caplog.text
    assert not any(
        "answer wait" in call.kwargs["text"] for call in app.bot.send_message.await_args_list
    )


async def test_telegram_access_long_message_and_conflict(app):
    for msg in [message("x", 99), message("/new@other"), message("y", 100, -1, 5)]:
        await app.ui.dispatch(msg)
    assert not app.fake.history and not app.bot.send_message.called
    await app.ui.dispatch(message("z" * 5000))
    app.bot.send_document.assert_awaited_once()
    assert len(app.bot.send_message.await_args.kwargs["text"]) <= 4096
    bot = MagicMock()
    bot.get_updates = AsyncMock(side_effect=Conflict("collision"))
    app.ui.bot = bot
    assert await app.ui.poll(asyncio.Event()) == 3


def test_cli_protection(app):
    for key in BAD_KEYS:
        with pytest.raises(ValueError):
            Settings.load({**app.env, key: ""})
    assert "secret" not in repr(app.settings)
    line = logging.makeLogRecord({"msg": "bot987:secret 123:secret"})
    assert "secret" not in Masked(app.settings.token).format(line)
    with lifecycle.inherit_or_acquire():
        assert lifecycle.running_pid() == os.getpid()
        assert lifecycle.acquire() is None
    assert not lifecycle.running_pid()


async def test_codex_readonly_and_resume(app):
    from openai_codex import ApprovalMode, Sandbox

    client = AsyncMock()
    client.thread_start.return_value.id = "x"
    client.thread_resume.return_value.id = "x"
    backend = CodexBackend("base", app.tmp_path, client=client)
    profile = app.route.profile
    await backend.create_thread(developer_instructions="old", profile=profile)
    opts = client.thread_start.await_args.kwargs
    assert opts["sandbox"] is Sandbox.read_only and opts["approval_mode"] is ApprovalMode.deny_all
    assert opts["config"]["web_search"] == "live"
    await backend.thread("x", "old", profile)
    assert not client.thread_resume.called
    await backend.thread("x", "changed", profile)
    client.thread_resume.assert_awaited_once()
    assert clean("a\ue200cite\ue202ref\ue201b") == "ab"
    client.account.return_value.account.root.type = "apiKey"
    from yia.core.models import ProviderUnavailable

    with pytest.raises(ProviderUnavailable):
        await backend.start()


def test_other_cwd_not_restorable(app):
    assert not app.store.undo(
        replace(app.route, profile=replace(app.route.profile, cwd=app.tmp_path)), "owner"
    )
