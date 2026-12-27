import asyncio
import importlib.util
import io
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from conftest import message
from telegram.error import RetryAfter

from yia import cli
from yia.backends.factory import BackendRegistry
from yia.core.models import SessionKey, TurnInterrupted
from yia.core.router import Router
from yia.scheduler.jobs import Jobs
from yia.scheduler.runner import Runner
from yia.settings import Settings


async def test_stop_waiting_for_slot(app):
    app.service.registry = BackendRegistry({"codex": app.fake}, {"codex": 1})
    first = asyncio.create_task(app.service.turn(app.route, "wait"))
    await asyncio.wait_for(app.fake.started.wait(), 1)
    second_route = app.router.resolve(SessionKey("telegram", "101"))
    second = asyncio.create_task(app.service.turn(second_route, "skip"))
    await asyncio.sleep(0.01)
    assert await app.service.stop(second_route.key)
    with pytest.raises(TurnInterrupted):
        await second
    app.fake.release.set()
    await first
    assert len(app.fake.history) == 1 and not app.service.inflight


async def test_retained_archive_not_restored_twice(app):
    await app.service.turn(app.route, "first")
    app.store.reset(app.route)
    assert app.store.undo(app.route, "owner")
    assert not app.store.undo(app.route, "owner")
    assert app.store.db.execute("SELECT restored_at FROM archived_sessions").fetchone()[0]


async def test_rm_inflight_job_does_not_resurrect_session(app):
    jobs = Jobs(app.settings, app.store)
    send = AsyncMock()
    runner = Runner(app.settings, app.store, app.service, send)
    now = datetime(2026, 12, 15, tzinfo=UTC)
    jobs.command("job", "add sample * * * * * --keep wait", now)
    tasks = await runner.tick(now + timedelta(minutes=1))
    await asyncio.wait_for(app.fake.started.wait(), 1)
    jobs.command("job", "rm sample", now)
    app.fake.release.set()
    await asyncio.gather(*tasks)
    assert not send.called
    assert not app.store.db.execute("SELECT * FROM sessions WHERE channel='job'").fetchall()
    assert app.store.db.execute("SELECT outcome FROM job_runs").fetchone()[0] == "skipped"


async def test_shutdown_interrupts_retry_delay(app, monkeypatch):
    monkeypatch.setenv("PTB_TIMEDELTA", "1")
    shutdown = asyncio.Event()
    bot = MagicMock()

    async def rate_limited(**kwargs):
        shutdown.set()
        raise RetryAfter(1000)

    bot.get_updates = rate_limited
    app.ui.bot = bot
    assert await asyncio.wait_for(app.ui.poll(shutdown), 1) == 0


def test_general_ownership_after_reconfiguration(app):
    key = SessionKey("telegram", "-123:1")
    enabled = replace(app.settings, group=-123, general=1)
    router = Router(enabled, app.store)
    assert router.resolve(key).profile.lane == "chat"
    assert not Router(replace(enabled, general=0), app.store).owns(key)
    assert not Router(replace(enabled, notify=key.external_id), app.store).owns(key)


async def test_chat_workspace_change_archives_old_thread(app):
    assert app.route.profile.cwd == app.tmp_path / "runtime/workspace"
    first = await app.service.turn(app.route, "first")
    cfg = Settings.load({**app.env, "YIA_WORKSPACE_DIR": str(app.tmp_path.parent)})
    route = Router(cfg, app.store).resolve(app.route.key)
    assert route.profile == replace(app.route.profile, cwd=app.tmp_path.parent)
    second = await app.service.turn(route, "second")
    assert second.thread_id != first.thread_id
    assert app.store.get(route).cwd == str(app.tmp_path.parent)
    assert not app.store.undo(route, "owner")
    assert app.store.undo(app.route, "owner")
    assert app.store.get(app.route).thread_id == first.thread_id


async def test_chat_workspace_startup(app, monkeypatch):
    monkeypatch.setenv("HOME", str(app.tmp_path))
    cfg = Settings.load({**app.env, "YIA_WORKSPACE_DIR": "~/chat folder"})
    workspace = app.tmp_path / "chat folder"
    backend = MagicMock(return_value=app.fake)
    monkeypatch.setattr("yia.backends.codex.CodexBackend", backend)
    monkeypatch.setattr(cli.TelegramAdapter, "poll", AsyncMock(return_value=0))
    assert await cli.run(cfg) == 0
    assert workspace.is_dir() and backend.call_args.args[1] == workspace
    assert (app.tmp_path / "runtime/jobs").is_dir()
    assert not (app.tmp_path / "runtime/workspace").exists()


def test_chat_workspace_relative_path_and_invalid_file(app):
    cfg = Settings.load({**app.env, "YIA_WORKSPACE_DIR": "local/chat"})
    assert cfg.workspace_dir == app.tmp_path / "local/chat"
    with pytest.raises(ValueError, match="채팅 작업 경로"):
        Settings.load({**app.env, "YIA_WORKSPACE_DIR": "config/persona.md"})


def test_configuration_examples(app):
    import shutil

    root = Path(__file__).resolve().parents[1]
    for name, ext in (("projects", "toml"), ("providers", "toml"), ("persona", "md")):
        shutil.copy(root / f"config/{name}.example.{ext}", f"config/{name}.{ext}")
    settings = dict(
        line.split("=", 1)
        for line in (root / ".env.example").read_text().splitlines()
        if line and not line.startswith("#")
    )
    result = Settings.load({**settings, **app.env})
    assert (
        set(result.providers) == {"codex", "claude"}
        and result.chat == "codex"
        and not result.projects
    )
    assert result.timeout == 600 and result.timezone.key == "Asia/Seoul"
    assert result.workspace_dir == app.tmp_path / "runtime/workspace"
    with pytest.raises(ValueError):
        Settings.load({**settings, **app.env, "YIA_NOTIFY_TARGET": "-999:2"})


@pytest.fixture
def watch(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "watch", Path(__file__).resolve().parents[1] / "scripts/watch.py"
    )
    watch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watch)
    monkeypatch.chdir(tmp_path)
    return watch


def test_document_monitor_diff_without_network(watch, monkeypatch):
    monkeypatch.setattr(watch, "SOURCES", {"test": "https://example.invalid"})

    def serve(label):
        data = f"<body><script>volatile</script><main>{'hello ' * 20}{label}</main></body>"
        monkeypatch.setattr(
            watch.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(data.encode())
        )
        watch.main()
        return Path("report.txt").read_text()

    assert not serve("version a") and not serve("version a")
    report = serve("billing change @name")
    assert "PRIORITY" in report and "billing" in report and "@name" not in report
    assert "volatile" not in report


def test_document_monitor_ignores_page_noise_and_unchanged_keywords(watch):
    def page(version):
        return watch.normalize(f"""
            <nav>New subscription {version}</nav>
            <article>
                <p>Using the Agent SDK with your subscription</p>
                <p>Updated: {version} hours ago</p>
                <p>Example {version}</p>
                <template>{{"docsConfig": "Billing {version}"}}</template>
                <h2>Related Articles</h2><a>Manage credits {version}</a>
            </article>
            <p>OAuth {version}</p>
        """)

    path = Path("claude-plan")
    assert not watch.change(path, page(1))
    assert not watch.change(path, page(2))
    assert path.read_text().splitlines() == [
        "Using the Agent SDK with your subscription",
        "Example 2",
    ]
    report = watch.change(path, page(3) + "\nOAuth access requires a paid subscription.")
    assert report == "+OAuth access requires a paid subscription."
    assert watch.change(path, page(4)) == "-OAuth access requires a paid subscription."


def test_document_monitor_reports_rate_changes(watch):
    path = Path("codex-credits")
    assert not watch.change(path, "Credits per 1M tokens\n50\n2.5\n250")
    assert watch.change(path, "Credits per 1M tokens\n50\n3\n250") == "-2.5\n+3"


def test_document_monitor_reads_inline_policy_text_without_alerting_on_format_changes(watch):
    path = Path("claude-plan")
    # Existing caches used one line per HTML text node.
    assert not watch.change(path, "SDK access requires a paid\nsubscription\nfor teams.")
    text = watch.normalize(
        "<p>SDK access requires a paid <a>subscription</a> for teams.</p><p>Read the guide.</p>"
    )
    assert not watch.change(path, text)
    assert path.read_text() == text
    assert not watch.change(path, text.replace("\nRead the guide.", " See the examples."))
    assert not watch.change(path, text)
    new = watch.normalize("<p>SDK access requires an <strong>API key</strong> for teams.</p>")
    assert watch.change(path, new) == (
        "-SDK access requires a paid subscription for teams.\n"
        "+SDK access requires an API key for teams."
    )


@pytest.mark.parametrize(
    ("source", "notice"),
    [
        (
            "codex-credits",
            "Why do some subscribers get promotional credits?\n"
            "We’re testing promotional credits with a small group of monthly subscribers. "
            "Credits are added automatically.",
        ),
        (
            "codex-plan",
            "This retirement doesn’t change API access or Codex sessions that use your own API key.",
        ),
        ("claude-plan", "Learn about your subscription and check your credit balance."),
        ("codex-sdk", "Read the OAuth and API key guide for setup instructions."),
        ("codex-plan", "There are no changes to billing or usage limits."),
        ("codex-credits", "This promotion adds $10 in credits to eligible accounts."),
        ("claude-sdk", "Does the SDK require an API key?"),
    ],
)
def test_document_monitor_ignores_informational_notices(watch, source, notice, capsys):
    path = Path(source)
    assert not watch.change(path, "Overview")
    updated = f"Overview\n{notice}"
    assert not watch.change(path, updated)
    assert capsys.readouterr().out == f"{source} changed without alert\n"
    assert path.read_text() == updated
    assert not watch.change(path, "Overview")


@pytest.mark.parametrize(
    "policy",
    [
        "OAuth now requires a paid subscription.",
        "You must use an API key for SDK access.",
        "Extra usage will be billed separately.",
        "The usage limit increased to 200 messages per week.",
        "The monthly subscription price is $25.",
        "Codex is no longer included in the Plus plan.",
        "API key access hasn't changed. OAuth access now requires a subscription.",
        "Billing is unchanged, but OAuth will be disabled.",
    ],
)
def test_document_monitor_reports_policy_changes_among_routine_edits(watch, policy):
    path = Path("codex-plan")
    assert not watch.change(path, "Overview")
    assert watch.change(path, f"Overview\nManage credits\n{policy}") == f"+{policy}"
    assert watch.change(path, "Overview") == f"-{policy}"


def test_document_monitor_filters_release_churn(watch, monkeypatch):
    url = watch.SOURCES["codex-releases"]
    assert url.endswith("/releases/latest")
    notes = "Fixed claude -p and Agent SDK\nAdded OAuth support\nNo breaking changes"
    response = json.dumps({"body": notes, "assets": ["deprecated"]}).encode()
    monkeypatch.setattr(watch.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(response))
    assert watch.fetch("codex-releases", url) == notes

    for source in watch.RELEASES:
        path = Path(source)
        assert not watch.change(path, "Deprecated old flag")
        assert not watch.change(path, notes)
        report = watch.change(path, "New features\nBreaking change: removed --old")
        assert report == "+Breaking change: removed --old"


def test_document_monitor_warns_once_per_outage_and_preserves_baseline(watch, monkeypatch):
    monkeypatch.setattr(watch, "SOURCES", {"claude-plan": "https://example.invalid"})

    def run(text=None):
        def fetch(*args):
            if text is None:
                raise TimeoutError
            return text

        monkeypatch.setattr(watch, "fetch", fetch)
        watch.main()
        return Path("report.txt").read_text()

    assert not run("Previous subscription limits")
    assert not run()
    assert "PRIORITY claude-plan" in run()
    assert not run()
    assert "-Previous subscription limits" in run("New subscription limits")
    assert not run()
    assert "PRIORITY claude-plan" in run()


async def test_claude_bad_auth_cannot_start(app, monkeypatch):
    from yia.backends.claude import ClaudeBackend
    from yia.core.models import ProviderUnavailable

    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(b'{"loggedIn":true,"authMethod":"apiKey"}', b""))
    proc.returncode = 0
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    with pytest.raises(ProviderUnavailable):
        await ClaudeBackend("base").start()


async def test_approval_restart_drops_button(app):
    old = app.ui.buttons
    task = asyncio.create_task(old.choose(app.route.key, 100, {"allow": "allow"}, 1, AsyncMock()))
    await asyncio.sleep(0.01)
    token = next(iter(old.pending))
    from yia.adapters.buttons import Buttons

    new = Buttons()
    query = MagicMock(data=f"{token}:allow", answer=AsyncMock())
    await new.handle(query, app.route.key, 100)
    assert query.answer.await_args.args and not task.done()
    old.cancel()
    assert await task is None


async def test_rejected_user_no_provider_or_command(app):
    for msg in (message("/remember other", 101, 100), message("/panic", 999, 999)):
        await app.ui.dispatch(msg)
    assert (
        not app.store.facts("owner") and not app.service.paused and not app.bot.send_message.called
    )
