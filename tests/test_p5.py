import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from conftest import message

from yia.core.models import Refused
from yia.health.metrics import usage_report
from yia.scheduler.jobs import Jobs
from yia.scheduler.runner import Runner

NOW = datetime(2026, 11, 2, 0, 0, tzinfo=UTC)


async def tick(runner, minutes):
    tasks = await runner.tick(NOW + timedelta(minutes=minutes))
    await asyncio.gather(*tasks)


def runners(app):
    return Jobs(app.settings, app.store), Runner(app.settings, app.store, app.service, AsyncMock())


async def test_one_shot_zero_tokens_and_skip(app):
    jobs, runner = runners(app)
    jobs.command("remind", "09:10 first", NOW)
    jobs.command("remind", "2026-11-02T09:05 expired", NOW)
    await tick(runner, 40)
    await tick(runner, 41)
    runner.send.assert_awaited_once()
    assert "first" in runner.send.await_args.args[1]
    assert not app.fake.history
    assert [r[0] for r in app.store.db.execute("SELECT outcome FROM job_runs ORDER BY run_id")] == [
        "skipped",
        "ok",
    ]
    assert not app.store.jobs()
    assert all(not row[0] for row in app.store.db.execute("SELECT payload FROM jobs"))
    assert "skipped" in usage_report(
        app.store,
        app.settings.timezone,
        NOW.astimezone(app.settings.timezone) + timedelta(minutes=45),
    )


@pytest.mark.parametrize("delay_ms", [5, 59999, 60000])
async def test_zero_grace_runs_only_in_scheduled_minute(app, delay_ms):
    app.settings = replace(app.settings, grace=0)
    jobs, runner = runners(app)
    jobs.command("remind", "09:01 once", NOW)
    jobs.command("job", 'add daily "1 9 * * *" --reminder repeat', NOW)
    now = NOW + timedelta(minutes=1, milliseconds=delay_ms)
    tasks = await runner.tick(now)
    await asyncio.gather(*tasks)
    assert not await runner.tick(now)
    outcomes = [row[0] for row in app.store.db.execute("SELECT outcome FROM job_runs")]
    expected = "ok" if delay_ms < 60000 else "skipped"
    assert outcomes == [expected, expected]
    assert runner.send.await_count == (2 if delay_ms < 60000 else 0)


async def test_cron_catchup_once_and_archive(app):
    jobs, runner = runners(app)
    jobs.command("job", 'add daily "*/5 * * * *" --provider=codex brief', NOW)
    jobs.command("job", "add memory */5 * * * * --keep previous", NOW)
    assert "daily" in jobs.command("jobs", "", NOW)
    await tick(runner, 57)
    await tick(runner, 57)
    await tick(runner, 60)
    assert runner.send.await_count == 4
    for text, threads in [("brief", 2), ("previous", 1)]:
        turns = [h for h in app.fake.history if h[1] == text]
        assert len({h[0] for h in turns}) == threads
        assert all(
            h[2]["profile"].lane == "scheduled" and not h[2]["profile"].writable for h in turns
        )
    jobs.command("job", "pause daily", NOW)
    jobs.command("job", "rm memory", NOW)
    await tick(runner, 65)
    assert len(app.fake.history) == 4
    assert app.store.db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    jobs.command("job", "resume daily", NOW + timedelta(minutes=66))
    await tick(runner, 70)
    assert len(app.fake.history) == 5
    jobs.command("job", "add memory 5 1 * * * --timezone=UTC --reminder UTC", NOW)
    assert app.store.find_job("memory")["next_run_at"] == "2026-11-02T01:05:00+00:00"


async def test_claim_recovery_overlap_and_failure(app):
    jobs, runner = runners(app)
    jobs.command("job", "add task * * * * * wait", NOW)
    tasks = await runner.tick(NOW + timedelta(minutes=1))
    await asyncio.wait_for(app.fake.started.wait(), 1)
    await tick(runner, 2)
    app.fake.release.set()
    await asyncio.gather(*tasks)
    app.fake.failure = RuntimeError()
    await tick(runner, 3)
    now = NOW + timedelta(minutes=4)
    job = app.store.due_jobs(now)[0]
    assert app.store.claim_job(job, now, None)
    assert not app.store.claim_job(job, now, None)
    app.store.recover_jobs()
    assert [
        row[0] for row in app.store.db.execute("SELECT outcome FROM job_runs ORDER BY run_id")
    ] == ["ok", "skipped", "error", "error"]


async def test_commands_no_model(app):
    for text in (
        "/remind 12:15 tea",
        "/job add hi 0 8 * * * Hello",
        "/jobs",
        "/job pause hi",
        "/job rm hi",
    ):
        await app.ui.dispatch(message(text))
    assert not app.fake.history and len(app.store.jobs()) == 1
    assert app.bot.send_message.await_count == 5
    jobs = Jobs(app.settings, app.store)
    for cmd, args in [
        ("remind", "2026-11-01T01:00 yesterday"),
        ("job", "add bad 75 25 * * * hi"),
        ("job", "add broken"),
    ]:
        with pytest.raises(Refused):
            jobs.command(cmd, args, NOW)
