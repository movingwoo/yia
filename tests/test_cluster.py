"""Real loopback TLS connections. Only Telegram and model calls are simulated."""

import asyncio
import shutil
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import Fake, message

from yia import cli
from yia.backends.factory import BackendRegistry
from yia.cluster import tls, wake
from yia.cluster.hub import Hosts
from yia.cluster.worker import Worker
from yia.core.models import ApprovalRequest, ToolActivity
from yia.core.router import Router
from yia.core.service import ConversationService
from yia.settings import Project, Settings
from yia.storage.sqlite import SQLite


async def eventually(predicate):
    async with asyncio.timeout(4):
        while not predicate():  # noqa: ASYNC110 - Observe state owned by the network tasks.
            await asyncio.sleep(0.01)


def test_worker_config_and_identity(app, monkeypatch):
    env = dict(YIA_MODE="worker", YIA_HOST_NAME="linux-2", TELEGRAM_ALLOWED_USER_IDS="100")
    assert Settings.load(env).token == ""
    assert Settings.load({**app.env, **env}).token == ""
    for change in ({"YIA_HOST_NAME": "../bad"}, {"YIA_HUB_PORT": "0"}, {"YIA_MODE": "other"}):
        with pytest.raises(ValueError):
            Settings.load({**app.env, **env, **change})
    with pytest.raises(KeyError):
        Settings.load({**env, "YIA_MODE": "hub"})
    monkeypatch.setattr("sys.argv", ["yia", "init-tls"])
    assert cli.main() == 0
    public = (tls.ROOT / "local.crt").read_bytes()
    assert not (tls.ROOT / "local.key").stat().st_mode & 0o077
    assert cli.main() == 2 and (tls.ROOT / "local.crt").read_bytes() == public


@pytest.fixture
async def cluster(app):
    a = app
    a.settings = a.ui.settings = replace(
        a.settings, mode="hub", host="linux1", group=-123, general=1, hub_port=0
    )
    a.ui.router = Router(a.settings, a.store)
    a.hub = a.ui.hosts
    a.root = a.tmp_path / "hub"
    tls.generate(a.root)
    a.nodes = {}
    names = ["mac", "linux2"]
    project = a.tmp_path / "notes"
    project.mkdir()
    for name in names:
        root = a.tmp_path / name
        tls.generate(root)
        shutil.copy(root / "local.crt", a.root / f"workers/{name}.crt")
        shutil.copy(a.root / "local.crt", root / "hub.crt")
    await a.hub.start(a.root)
    port = a.hub.server.sockets[0].getsockname()[1]
    try:
        for name in names:
            root = a.tmp_path / name
            cfg = replace(
                a.settings,
                mode="worker",
                host=name,
                token="",
                hub_port=port,
                workspace_dir=root,
                projects={"notes": Project(project, "codex", (), False)},
            )
            store = SQLite(root / "db.sqlite")
            fake = Fake()
            registry = BackendRegistry({"codex": fake}, {"codex": 2})
            service = ConversationService(store, registry, "owner", "persona")
            worker = Worker(cfg, service, Router(cfg, store))
            stop = asyncio.Event()
            task = asyncio.create_task(worker.run(stop, root))
            a.nodes[name] = NS(
                worker=worker, store=store, fake=fake, stop=stop, task=task, root=root
            )
        await eventually(lambda: len(a.hub.peers) == len(names))
        a.mac, a.linux = a.nodes.values()
        yield a
    finally:
        for node in a.nodes.values():
            node.stop.set()
        await asyncio.wait_for(asyncio.gather(*(n.task for n in a.nodes.values())), 5)
        await a.hub.close()
        for node in a.nodes.values():
            node.store.close()


async def dm(a, text, user=100):
    await asyncio.wait_for(a.ui.dispatch(message(text, user, user)), 3)
    return a.bot.send_message.await_args.kwargs["text"]


async def topic(a, text, number=5):
    await asyncio.wait_for(a.ui.dispatch(message(text, 100, -123, number)), 3)


async def test_standalone_has_no_listener_and_accepts_start(app):
    await app.ui.hosts.start()
    assert app.ui.hosts.server is None
    assert "/status" in await dm(app, "/start")
    assert "linux · 온라인 · 선택됨" in await dm(app, "/hosts")
    assert "[linux]" in await dm(app, "/host")
    assert not app.fake.history


async def test_host_routing_and_separate_stores(cluster):
    a = cluster
    names = await dm(a, "/hosts")
    assert all(n in names for n in ("linux1", "mac", "linux2"))
    await dm(a, "local")
    assert "등록되지" in await dm(a, "/host unknown")
    assert "[mac]" in await dm(a, "/host mac")
    assert "[mac] chat / codex" in await dm(a, "/status")
    assert "answer apple" == await dm(a, "apple")
    await dm(a, "/remember green")
    assert "green" in await dm(a, "/memory")
    await dm(a, "/host linux2")
    assert "green" not in await dm(a, "/memory")
    await dm(a, "pear")
    await dm(a, "/host mac")
    await dm(a, "resume")
    await dm(a, "other", 101)
    assert [item[1] for item in a.fake.history] == ["local", "other"]
    assert [item[1] for item in a.linux.fake.history] == ["pear"]
    assert [item[0] for item in a.mac.fake.history] == ["codex-1", "codex-1"]
    assert a.mac.fake.history[0][2]["profile"].cwd == a.mac.root
    assert not a.store.facts("owner")
    await a.ui.dispatch(message("/host linux1", 202, 202))
    assert not a.store.state("host:202")
    await dm(a, "x" * 5000)
    a.bot.send_document.assert_awaited_once()
    assert a.bot.send_document.await_args.kwargs["chat_id"] == 100


async def test_disconnected_host_stays_selected_and_reconnects(cluster):
    a = cluster
    await dm(a, "/host mac")
    before = a.hub.peers["mac"]
    before.link.writer.close()
    await eventually(lambda: "mac" not in a.hub.peers)
    assert "오프라인" in await dm(a, "lost")
    assert not a.fake.history
    await eventually(lambda: "mac" in a.hub.peers)
    assert before is not a.hub.peers["mac"]
    await dm(a, "back")
    assert [item[1] for item in a.mac.fake.history] == ["back"]
    a.mac.stop.set()
    await eventually(lambda: "mac" not in a.hub.peers)
    # A new gateway object reads the saved choice without rerouting to the local host.
    replacement = Hosts(a.ui)
    await replacement.dispatch(a.route.key, 100, "", "private")
    assert "오프라인" in a.bot.send_message.await_args.kwargs["text"]
    assert not a.fake.history
    await dm(a, "/host linux1")
    assert "answer ok" == await dm(a, "ok")


async def test_wake_unavailable_does_not_change_routing(cluster):
    a = cluster
    assert "온라인" in await dm(a, "/wake mac")
    assert "등록되지" in await dm(a, "/wake unknown")
    a.mac.stop.set()
    await eventually(lambda: "mac" not in a.hub.peers)
    assert "깨우기 조건" in await dm(a, "/wake mac")
    assert not a.store.state("host:100")
    assert "오프라인" in await dm(a, "/host mac")
    assert a.store.state("host:100") == "mac"
    assert "오프라인" in await dm(a, "offline text")
    assert not a.fake.history and not a.mac.fake.history


@pytest.fixture
def wol(monkeypatch):
    # Use real hub and worker TLS sessions with a synthetic network adapter.
    mac = "02:00:01:02:03:04"

    def inspect(local, peer, identity, advertised, pinned):
        if identity is None:
            return mac
        return "verified" if advertised == mac else None

    monkeypatch.setattr(wake, "_inspect", inspect)
    send = Mock(return_value=True)
    monkeypatch.setattr(wake, "send", send)
    return send


async def test_auto_wake_joins_requests_and_reports_authenticated_reconnect(
    wol, cluster, monkeypatch
):
    a = cluster
    assert "WoL 감지" in await dm(a, "/hosts")
    assert "온라인" in await dm(a, "/wake mac")
    await dm(a, "/host mac")
    a.hub.peers["mac"].link.writer.close()
    await eventually(lambda: "mac" not in a.hub.peers)
    assert "오프라인" in await dm(a, "/host")
    assert "오프라인" in await dm(a, "do not queue")
    wol.assert_not_called()
    assert "신호를 보냈어요" in await dm(a, "/host mac")
    assert "이미" in await dm(a, "/wake")
    assert "이미" in await dm(a, "/wake mac", 101)
    assert not a.store.state("host:101")
    wol.assert_called_once_with("verified", tls.read_cert(a.mac.root / "local.crt"), None)
    # An updated worker with detection disabled clears the previous capability.
    monkeypatch.setattr(wake, "_inspect", lambda *args: None)
    await eventually(lambda: "mac" in a.hub.peers and not a.hub.waking and not a.ui.tasks)
    assert not a.store.state("wake:mac")
    assert not a.mac.fake.history
    recipients = [
        call.kwargs["chat_id"]
        for call in a.bot.send_message.await_args_list
        if "다시 연결됐어요" in call.kwargs["text"]
    ]
    assert sorted(recipients) == [100, 101]


async def test_manual_wake_timeout_failure_panic_and_revoke(wol, cluster, monkeypatch):
    a = cluster
    a.mac.stop.set()
    await eventually(lambda: "mac" not in a.hub.peers)
    wol.return_value = False
    assert "실패" in await dm(a, "/wake mac")
    assert not a.hub.waking
    monkeypatch.setattr("yia.cluster.hub.WAKE_TIMEOUT", 0.03)
    wol.return_value = True
    assert "신호를 보냈어요" in await dm(a, "/wake mac")
    assert not a.store.state("host:100")
    await eventually(lambda: not a.hub.waking and not a.ui.tasks)
    assert "재연결을 확인하지 못했어요" in a.bot.send_message.await_args.kwargs["text"]
    monkeypatch.setattr("yia.cluster.hub.WAKE_TIMEOUT", 90)
    await dm(a, "/wake mac")
    assert a.hub.waking
    await dm(a, "/panic")
    assert not a.hub.waking
    assert "비상 중단" in await dm(a, "/wake mac")
    assert "오프라인" in await dm(a, "/host mac")
    assert wol.call_count == 3
    a.ui.settings = replace(a.settings, pair_owner=100)
    await dm(a, "/unpair mac")
    assert not a.store.state("wake:mac")
    assert "등록되지" in await dm(a, "/wake mac")


async def test_remote_stop_and_panic(cluster):
    a = cluster
    await dm(a, "/host mac")
    task = asyncio.create_task(a.ui.dispatch(message("wait")))
    await eventually(a.mac.fake.started.is_set)
    assert "진행 중" in await dm(a, "/host linux2")
    assert "중단" in await dm(a, "/stop")
    await asyncio.wait_for(task, 2)
    assert a.mac.fake.release.is_set() and not a.mac.worker.service.inflight
    await dm(a, "/panic")
    assert a.service.paused and all(n.worker.service.paused for n in a.nodes.values())
    a.hub.peers["mac"].link.writer.close()
    await eventually(lambda: "mac" not in a.hub.peers)
    await eventually(lambda: "mac" in a.hub.peers)
    assert a.mac.worker.service.paused


async def test_clean_on_worker_requires_same_user_and_topic(cluster):
    a = cluster
    await dm(a, "local")
    await dm(a, "/new")
    await topic(a, "/host@yia_bot mac")
    await topic(a, "remote")
    await topic(a, "/new@yia_bot")
    for store in (a.store, a.mac.store):
        with store.db:
            store.db.execute("UPDATE archived_sessions SET archived_at='2020-01-01T00:00:00+00:00'")
    task = asyncio.create_task(topic(a, "/clean@yia_bot 7"))
    await eventually(lambda: a.ui.buttons.pending)
    token = next(iter(a.ui.buttons.pending))
    notice = a.bot.send_message.await_args.kwargs
    assert notice["text"].startswith("[mac] codex") and "7일 이상" in notice["text"]
    assert [b.text for b in notice["reply_markup"].inline_keyboard[0]] == ["취소", "보관 기록 삭제"]

    async def click(user, number):
        event = message("button", user, -123, number)
        event.callback_query = NS(message=event.message, data=token + ":clean", answer=AsyncMock())
        await a.ui.dispatch(event)
        return event.callback_query.answer.await_args.args

    assert await click(101, 5) and await click(100, 6)
    assert not task.done() and a.mac.store.db.execute("SELECT 1 FROM archived_sessions").fetchone()
    assert not await click(100, 5)
    await task
    assert await click(100, 5)
    assert not a.mac.store.db.execute("SELECT 1 FROM archived_sessions").fetchone()
    assert a.store.db.execute("SELECT 1 FROM archived_sessions").fetchone()


async def test_dm_workspace_uses_selected_workers_path_and_approval_mode(cluster):
    a = cluster
    for node in a.nodes.values():
        (node.root / "notes").mkdir()
        node.fake.capabilities = replace(node.fake.capabilities, approvals=False)
    a.linux.worker.settings = replace(a.linux.worker.settings, yolo=True)
    await dm(a, "/host linux2")
    assert "추가 승인 생략 (YOLO)" in await dm(a, "/status")
    turn = asyncio.create_task(dm(a, "/work notes test"))
    await eventually(lambda: a.ui.buttons.pending)
    token = next(iter(a.ui.buttons.pending))
    assert a.ui.buttons.pending[token].options == {"scoped", "cli", "deny"}
    event = message("button", 101, 101)
    event.callback_query = NS(message=event.message, data=token + ":cli", answer=AsyncMock())
    await a.ui.dispatch(event)
    assert not turn.done()
    event.message.chat.id = event.effective_user.id = 100
    await a.ui.dispatch(event)
    assert "answer test" == await turn
    assert a.linux.fake.history[-1][2]["profile"].cli
    assert a.linux.fake.history[-1][2]["profile"].cwd == a.linux.root / "notes"
    await dm(a, "/host mac")
    assert "승인 요청" in await dm(a, "/status")
    task = asyncio.create_task(dm(a, "/work notes test"))
    await eventually(lambda: a.ui.buttons.pending)
    assert str(a.mac.root / "notes") in a.bot.send_message.await_args.kwargs["text"]
    await a.ui.dispatch(event)
    assert not task.done()
    await dm(a, "/stop")
    await task
    assert not a.mac.fake.history and not a.ui.buttons.pending and not a.fake.history


async def test_remote_dm_tool_grant_expires_after_one_work_turn(cluster):
    a = cluster
    await dm(a, "/host mac")
    root = a.mac.root / "notes"
    root.mkdir()
    a.ui.choose = AsyncMock(side_effect=["scoped", "session", "scoped", "deny"])
    original = a.mac.fake.run_turn
    decisions = []

    async def check(*args, **kwargs):
        events = kwargs["events"]
        request = ApprovalRequest("Bash", "pytest", str(root))
        decision = await events.request_approval(request)
        decisions.append(decision)
        if decision == "session":
            decisions.append(await events.request_approval(request))
        return await original(*args, **kwargs)

    a.mac.fake.run_turn = check
    await dm(a, "/work notes first")
    assert not a.mac.worker.grants
    assert a.ui.choose.await_args.args[3]["session"] == "이번 작업 동안 허용"
    await dm(a, "/work notes second")
    assert decisions == ["session", "allow", "deny"]


async def test_remote_model_menu_updates_only_selected_host_and_expires_on_switch(cluster):
    a = cluster
    await dm(a, "/host mac")
    assert "[mac] codex" in await dm(a, "/model")
    assert not a.hub.busy and not a.hub.peers["mac"].active
    rows = a.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    tap = message("model")
    tap.message.reply_markup = NS(inline_keyboard=rows)
    tap.callback_query = NS(
        message=tap.message,
        data=rows[0][0].callback_data,
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
    )
    await a.ui.dispatch(tap)
    tap.callback_query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)
    assert "test-codex" in await dm(a, "/status")
    await dm(a, "/model")
    rows = a.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    tap.message.reply_markup = NS(inline_keyboard=rows)
    tap.callback_query.data = rows[-1][0].callback_data
    await dm(a, "/host linux2")
    await a.ui.dispatch(tap)
    assert "만료" in tap.callback_query.answer.await_args.args[0]
    assert "test-codex" not in await dm(a, "/status")
    await dm(a, "/host mac")
    assert not a.fake.history and not a.mac.fake.history
    await dm(a, "go")
    profile = a.mac.fake.history[-1][2]["profile"]
    assert (profile.model, profile.effort) == ("test-codex", "medium")


async def test_topic_approval_is_scoped_and_dropped_on_switch(cluster):
    a = cluster
    await topic(a, "/host@yia_bot mac")
    await topic(a, "chat")
    await topic(a, "/host@yia_bot linux2", 6)
    await topic(a, "another topic", 6)
    assert len(a.linux.fake.history) == 1 and len(a.mac.fake.history) == 1
    await topic(a, "/bind@yia_bot notes")
    a.mac.fake.capabilities = replace(a.mac.fake.capabilities, approvals=False)
    original = a.mac.fake.run_turn

    async def report(*args, **kwargs):
        await kwargs["events"].on_progress(ToolActivity("Write", "notes.md"))
        return await original(*args, **kwargs)

    a.mac.fake.run_turn = report
    task = asyncio.create_task(topic(a, "approved"))
    await eventually(lambda: a.ui.buttons.pending)
    token = next(iter(a.ui.buttons.pending))
    assert "[mac]" in a.bot.send_message.await_args.kwargs["text"]
    update = message("button", 100, -123, 6)
    update.callback_query = NS(message=update.message, data=token + ":session", answer=AsyncMock())
    await a.ui.dispatch(update)
    assert not task.done()
    update.message.message_thread_id = 5
    await a.ui.dispatch(update)
    await task
    assert a.mac.worker.grants
    a.bot.send_message.return_value.edit_text.assert_awaited_with("answer approved")
    await topic(a, "/host@yia_bot linux2")
    assert not a.mac.worker.grants
    await topic(a, "/host@yia_bot mac")
    task = asyncio.create_task(topic(a, "pending"))
    await eventually(lambda: a.ui.buttons.pending)
    await a.ui.dispatch(update)
    assert not task.done()
    a.hub.peers["mac"].link.writer.close()
    await task
    await eventually(lambda: not a.ui.buttons.pending)
    assert all(item[1] != "pending" for item in a.mac.fake.history)


async def test_worker_cannot_redirect_or_impersonate(cluster):
    a = cluster
    await dm(a, "/host mac")
    with pytest.raises(ConnectionError):
        await a.mac.worker.link.call("send", ticket="expired", text="oops")
    assert not any(c.kwargs["text"] == "oops" for c in a.bot.send_message.await_args_list)
    await a.mac.worker.notify("check")
    assert a.bot.send_message.await_args.kwargs["text"] == "[mac] check"
    assert a.bot.send_message.await_args.kwargs["chat_id"] == 100
    a.linux.stop.set()
    await eventually(lambda: "linux2" not in a.hub.peers)
    ctx, _ = tls.worker_context(a.mac.root)
    from yia.cluster.link import VERSION, Link, policy

    cfg = a.mac.worker.settings
    reader, writer = await asyncio.open_connection(
        cfg.hub_address, cfg.hub_port, ssl=ctx, server_hostname=tls.SERVER_NAME
    )
    link = Link(reader, writer)
    await link.send(version=VERSION, host="linux2", policy=policy(cfg))
    with pytest.raises(ConnectionError):
        await link.receive()
    await link.close()
    assert "linux2" not in a.hub.peers


async def test_unregistered_certificate_and_policy_are_rejected(cluster):
    from yia.cluster.link import VERSION, Link, policy

    a = cluster
    cfg = a.mac.worker.settings
    a.mac.stop.set()
    await eventually(lambda: "mac" not in a.hub.peers)
    stranger = a.tmp_path / "stranger"
    tls.generate(stranger)
    shutil.copy(a.root / "local.crt", stranger / "hub.crt")

    async def rejected(root, allow):
        ctx, _ = tls.worker_context(root)
        reader, writer = await asyncio.open_connection(
            cfg.hub_address, cfg.hub_port, ssl=ctx, server_hostname=tls.SERVER_NAME
        )
        link = Link(reader, writer)
        try:
            await link.send(version=VERSION, host="mac", policy=allow)
            await link.receive()
        finally:
            await link.close()

    async with asyncio.timeout(4):
        for root, allow in ((stranger, policy(cfg)), (a.mac.root, policy(a.settings)[:-1])):
            with pytest.raises(OSError):
                await rejected(root, allow)
    assert "mac" not in a.hub.peers


async def test_stop_while_waiting_for_remote_approval(cluster):
    a = cluster
    await topic(a, "/host@yia_bot mac")
    await topic(a, "/bind@yia_bot notes")
    a.mac.fake.capabilities = replace(a.mac.fake.capabilities, approvals=False)
    turn = asyncio.create_task(topic(a, "needs approval"))
    await eventually(lambda: a.ui.buttons.pending)
    await topic(a, "/stop@yia_bot")
    await turn
    assert not a.mac.fake.history and not a.ui.buttons.pending
    assert not a.hub.busy
    await topic(a, "/host@yia_bot linux2")
    assert a.store.state("host:-123:5") == "linux2"


async def test_real_worker_process_without_bot_token(app):
    import json
    import os
    import sys
    from datetime import datetime

    from yia.health.checks import versions

    root = app.tmp_path / "worker"
    hub = app.tmp_path / "hub"
    tls.generate(hub)
    tls.generate(root / tls.ROOT)
    shutil.copy(root / tls.ROOT / "local.crt", hub / "workers/mac.crt")
    shutil.copy(hub / "local.crt", root / tls.ROOT / "hub.crt")
    shutil.copytree(app.tmp_path / "config", root / "config")
    # The daily check is already complete. Never send a model prompt from this test.
    store = SQLite(root / "data/yia.db")
    today = datetime.now(app.settings.timezone).date().isoformat()
    store.set_state("daily", today + json.dumps(await versions(), sort_keys=True))
    store.close()
    app.ui.settings = replace(app.settings, mode="hub", hub_port=0)
    hosts = app.ui.hosts
    await hosts.start(hub)
    port = hosts.server.sockets[0].getsockname()[1]
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "yia",
        "run",
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(root),
            "CODEX_HOME": str(root / ".codex"),
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "HTTP_PROXY": "http://127.0.0.1:1",
            "TELEGRAM_ALLOWED_USER_IDS": "100,101",
            "YIA_MODE": "worker",
            "YIA_HOST_NAME": "mac",
            "YIA_HUB_PORT": str(port),
        },
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        await eventually(lambda: "mac" in hosts.peers)
        await dm(app, "/host mac")
        assert "[mac] chat / codex" in await dm(app, "/status")
        await dm(app, '/job add remote "0 8 * * *" --reminder walk')
        assert "remote · reminder" in await dm(app, "/jobs")
        assert not app.fake.history and not app.store.jobs()
    finally:
        if proc.returncode is None:
            proc.terminate()
        try:
            _, logs = await asyncio.wait_for(proc.communicate(), 8)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        finally:
            await hosts.close()
    assert proc.returncode == 0 and b"worker_ready" in logs
