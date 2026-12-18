from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import message

from yia.core.models import SessionKey

NOW = datetime(2026, 12, 18, 9, tzinfo=UTC)


@pytest.fixture
def clock(monkeypatch):
    clock = Mock(wraps=datetime)
    clock.now.return_value = NOW
    monkeypatch.setattr("yia.core.service.datetime", clock)
    return clock


async def archive(app, age):
    await app.service.turn(app.route, "message")
    session = app.store.get(app.route)
    await app.ui.dispatch(message("/new"))
    with app.store.db:
        app.store.db.execute(
            "UPDATE archived_sessions SET archived_at=? WHERE thread_id=?",
            ((NOW - age).isoformat(), session.thread_id),
        )
    return session


def records(app):
    return [row[0] for row in app.store.db.execute("SELECT thread_id FROM archived_sessions")]


async def ask(app, command):
    await app.ui.dispatch(message(command))
    return app.bot.send_message.await_args.kwargs["text"]


async def test_clean_only_confirmed_age_preserves_current_memory_and_undo(app, clock):
    await archive(app, timedelta(days=30))
    recent = await archive(app, timedelta(days=30) - timedelta(microseconds=1))
    await ask(app, "current")
    await ask(app, "/remember tea")
    active = app.store.get(app.route)
    assert "보관 기록 2건 · 30일 이상 1건" in await ask(app, "/status")

    async def confirm(key, user, text, choices):
        assert key == app.route.key and user == 100
        assert "30일 이상" in text and "1건" in text and "/undo" in text
        assert "Telegram" in text and "CLI" in text and "clean" in choices
        assert len(records(app)) == 2 and not app.store.db.in_transaction
        clock.now.return_value += timedelta(seconds=1)
        return "clean"

    app.ui.choose = confirm
    assert "1건을 삭제" in await ask(app, "/clean")
    assert records(app) == [recent.thread_id]
    assert app.store.get(app.route) == active and app.store.facts("owner") == [(1, "tea")]
    assert len(app.fake.history) == 3
    await ask(app, "/undo")
    assert app.store.get(app.route) == recent


async def test_clean_custom_days_and_restored_history(app, clock):
    restored = await archive(app, timedelta(days=10))
    await ask(app, "/undo")
    app.ui.choose = AsyncMock(return_value="clean")
    assert "기록이 없어요" in await ask(app, "/clean")
    app.ui.choose.assert_not_awaited()
    assert "1건을 삭제" in await ask(app, "/clean 7")
    assert "7일 이상" in app.ui.choose.await_args.args[2]
    assert not records(app) and app.store.get(app.route) == restored
    assert "이전 대화가 없어요" in await ask(app, "/undo")


async def test_clean_rejects_invalid_periods_and_requires_explicit_confirmation(app, clock):
    old = await archive(app, timedelta(days=90))
    app.ui.settings = replace(app.settings, yolo=True)
    app.ui.choose = AsyncMock(side_effect=["cancel", None, "allow"])
    for arg in ("0", "-1", "1.5", "help", "7 yes", "9" * 50):
        assert "사용법" in await ask(app, "/clean " + arg)
    app.ui.choose.assert_not_awaited()
    for _ in range(3):
        assert "취소" in await ask(app, "/clean")
    assert records(app) == [old.thread_id]


async def test_clean_expires_without_deleting_or_blocking_the_chat(app, clock):
    old = await archive(app, timedelta(days=60))
    app.ui.settings = replace(app.settings, timeout=0.01)
    assert "취소" in await ask(app, "/clean")
    assert not app.ui.buttons.pending
    assert records(app) == [old.thread_id]
    assert "이전 대화를 복구" in await ask(app, "/undo")
    assert app.store.get(app.route) == old


async def test_clean_matches_undo_scope(app, clock):
    base = await archive(app, timedelta(days=60))
    await ask(app, '/job add brief "0 9 * * *" --keep news')
    job = app.store.find_job("brief")
    changes = [
        dict(external_id="101"),
        dict(provider_id="claude"),
        dict(channel="job", external_id=str(job["job_id"]), lane="scheduled"),
        dict(identity_id="other"),
        dict(lane="work"),
        dict(cwd=str(app.tmp_path / "other")),
    ]
    for i, change in enumerate(changes):
        other = replace(base, thread_id=f"other-{i}", **change)
        app.store.save(other)
        key = SessionKey(other.channel, other.external_id)
        app.store.reset(replace(app.route, key=key, provider=other.provider_id))
    with app.store.db:
        app.store.db.execute("UPDATE archived_sessions SET archived_at='2020-01-01T00:00:00+00:00'")
    app.ui.choose = AsyncMock(return_value="clean")
    assert len(records(app)) == len(changes) + 1
    assert "보관 기록 1건 · 30일 이상 1건" in await ask(app, "/status")
    assert "1건을 삭제" in await ask(app, "/clean")
    assert set(records(app)) == {f"other-{i}" for i in range(len(changes))}


async def test_clean_rolls_back_if_eligible_count_changes(app, clock):
    await archive(app, timedelta(days=60))
    await archive(app, timedelta(days=1))

    async def change(*args):
        with app.store.db:
            app.store.db.execute(
                "UPDATE archived_sessions SET archived_at='2020-01-01T00:00:00+00:00'"
            )
        return "clean"

    app.ui.choose = change
    assert "삭제하지 않았어요" in await ask(app, "/clean")
    assert len(records(app)) == 2
