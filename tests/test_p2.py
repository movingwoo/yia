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


def test_new_workflow_has_a_full_observation_window(app):
    health = HealthCheck(replace(app.settings, repository="org/repo"), app.store, app.service, None)
    now = datetime.now(UTC)
    assert health.nightly([], now) == []
    assert health.nightly([], now + timedelta(hours=48)) == []
    later = now + timedelta(hours=49)
    assert "48시간" in health.nightly([], later)[0]
    assert not health.nightly([{"updated_at": later.isoformat()}], later)
    assert not health.nightly([], later)


async def test_github_unreadable_private_repo_grouped_and_rearmed(app, monkeypatch):
    import httpx

    from yia.core.models import TurnOutcome

    monkeypatch.setattr("yia.health.checks.versions", AsyncMock(return_value={"yia": "1"}))
    app.fake.run_turn = AsyncMock(return_value=TurnOutcome("YIA_OK", 50))
    notify = AsyncMock()
    settings = replace(app.settings, repository="org/private", github_token="sensitive")
    now = datetime.now(UTC)
    status = 404

    async def get(self, path):
        request = httpx.Request("GET", self.base_url.join(path))
        if status != 200 or path == "releases/latest":
            return httpx.Response(
                404 if status == 200 else status, request=request, text="sensitive"
            )
        payload = (
            {"workflow_runs": [{"updated_at": now.isoformat()}]}
            if path.startswith("actions")
            else []
        )
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr("httpx.AsyncClient.get", get)
    for day, code in enumerate([404, 404, 403, 200, 403]):
        status = code
        now = now.replace(hour=12) + timedelta(days=1)
        await HealthCheck(settings, app.store, app.service, notify).check(now)
        assert notify.await_count == [1, 1, 2, 2, 3][day]
    first = notify.await_args_list[0].args[0]
    assert "nightly·issue 조회 불가" in first and "404" in first and "YIA_GITHUB_TOKEN" in first
    assert "48시간" not in first and "release" not in first
    assert "sensitive" not in str(notify.await_args_list) + app.store.state("health.failures")
    assert "403" in notify.await_args.args[0]


async def test_provider_error_reasons_repeat_only_in_weekly_summary(app, monkeypatch):
    monkeypatch.setattr("yia.health.checks.versions", AsyncMock(return_value={"yia": "1"}))
    notify = AsyncMock()
    health = HealthCheck(app.settings, app.store, app.service, notify)
    now = datetime.now(UTC)
    app.fake.failure = ProviderUnavailable("auth")
    await health.check(now)
    assert "카나리 실패" in notify.await_args.args[0] and "구독 로그인" in notify.await_args.args[0]
    await health.check(now + timedelta(days=1))
    notify.assert_awaited_once()
    await health.check(now + timedelta(days=7))
    assert "미해결" in notify.await_args.args[0]
    app.fake.failure = ProviderUnavailable("rate_limit")
    await health.check(now + timedelta(days=8))
    assert "사용 한도 초과" in notify.await_args.args[0]
    assert "ProviderUnavailable" not in str(notify.await_args_list)


async def test_login_failure_does_not_trigger_another_login_or_trip_circuit(app, monkeypatch):
    monkeypatch.setattr("yia.health.checks.versions", AsyncMock(return_value={"yia": "1"}))
    app.fake.start = AsyncMock(side_effect=ProviderUnavailable("auth"))
    notify = AsyncMock()
    await HealthCheck(app.settings, app.store, app.service, notify).check(datetime.now(UTC))
    assert "카나리 생략" in notify.await_args.args[0] and "로그인" in notify.await_args.args[0]
    app.fake.start.assert_awaited_once()
    assert app.service.registry.available("codex") and not app.fake.history
