import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from conftest import Fake, message

from yia.backends.factory import BackendRegistry
from yia.core.metrics import Metric
from yia.core.models import ProviderUnavailable
from yia.health.checks import HealthCheck
from yia.health.metrics import anomalies, usage_report


async def test_credits_and_status(app):
    await app.service.turn(app.route, "hi")
    report = usage_report(app.store, app.settings.timezone)
    assert report.count("codex 1턴 · 입력 80 · 출력 40 · 캐시 12.5%") == 2
    now = datetime.now(UTC)
    for _ in range(5):
        app.store.metric(
            Metric(
                (now - timedelta(hours=1)).isoformat(),
                "codex",
                "chat",
                "error",
                5,
                None,
                None,
                None,
            )
        )
    assert "오류율" in anomalies(app.store, now)[0]


async def test_circuit_limit_and_retry(app):
    app.fake.failure = ProviderUnavailable("auth")
    other = Fake("claude")
    reg = BackendRegistry({"codex": app.fake, "claude": other}, {"codex": 1, "claude": 1})
    app.service.registry = reg
    for _ in range(2):
        task = asyncio.create_task(app.ui.dispatch(message("test")))
        await asyncio.sleep(0.01)
        assert not other.history
        data = (
            app.bot.send_message.await_args.kwargs["reply_markup"]
            .inline_keyboard[0][0]
            .callback_data
        )
        event = message("ignored")
        event.callback_query = NS(message=event.message, data=data, answer=AsyncMock())
        event.effective_user.id = 101
        await app.ui.dispatch(event)
        assert not task.done()
        event.effective_user.id = 100
        await app.ui.dispatch(event)
        await asyncio.wait_for(task, 1)
        await app.ui.dispatch(event)
        assert app.router.resolve(app.route.key).provider == "codex"
        assert len(other.history) == 1
        other.history.clear()
    assert not reg.available("codex")
    with pytest.raises(ProviderUnavailable):
        await app.service.turn(app.route, "unavailable")
    assert len(app.fake.history) == 2


async def test_semaphore(app):
    app.service.registry = BackendRegistry({"codex": app.fake}, {"codex": 1})
    slow = asyncio.create_task(app.ui.dispatch(message("wait")))
    await asyncio.wait_for(app.fake.started.wait(), 1)
    other = asyncio.create_task(app.ui.dispatch(message("other", 101, 101)))
    await asyncio.sleep(0.01)
    assert len(app.fake.history) == 1
    app.fake.release.set()
    await asyncio.gather(slow, other)
    assert len(app.fake.history) == 2


async def test_canary_drift_and_daily(app, monkeypatch):
    v = AsyncMock(return_value={"yia": "1", "codex": "1"})
    monkeypatch.setattr("yia.health.checks.versions", v)
    notify = AsyncMock()
    health = HealthCheck(app.settings, app.store, app.service, notify)
    now = datetime.now(UTC)
    await health.check(now)
    await health.check(now)
    assert len(app.fake.history) == 1 and app.fake.history[0][2]["profile"].ephemeral
    assert not app.store.db.execute("SELECT * FROM sessions").fetchall()
    app.fake.failure = ProviderUnavailable("rate_limit")
    v.return_value = {"yia": "1", "codex": "2"}
    await health.check(now + timedelta(days=1))
    alert = notify.await_args.args[0]
    assert "버전 2" in alert and "카나리 실패" in alert


async def test_canary_timeout_drift_and_heartbeat(app, monkeypatch):
    check = HealthCheck(
        replace(app.settings, repository="o/r"), app.store, app.service, AsyncMock()
    )
    app.store.set_state("baseline.codex", "30")
    assert any("30%" in m for m in await check.canary("codex"))
    now = datetime.now(UTC)

    async def get(self, path):
        payload = (
            {"workflow_runs": [{"updated_at": (now - timedelta(hours=49)).isoformat()}]}
            if path.startswith("actions")
            else ({"tag_name": "v1"} if path == "releases/latest" else [])
        )
        return NS(status_code=200, raise_for_status=lambda: NS(json=lambda: payload))

    monkeypatch.setattr("httpx.AsyncClient.get", get)
    assert "48시간" in (await check.github(now))[0]


def test_schema_and_registry_contract(app):
    import inspect

    from openai_codex import ApprovalMode, AsyncCodex, AsyncThread, Sandbox

    assert ApprovalMode.deny_all and Sandbox.workspace_write and Sandbox.read_only
    assert {"model", "sandbox", "config", "developer_instructions", "approval_mode"} <= set(
        inspect.signature(AsyncCodex.thread_start).parameters
    )
    assert callable(AsyncThread.compact)
    assert app.store.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
