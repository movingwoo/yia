"""Pair over real TLS on loopback, without using a Telegram token or model account."""

import asyncio
import json
import os
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from conftest import message
from cryptography.hazmat.primitives import serialization

from yia import envsync
from yia.cluster import join, pairing, tls
from yia.cluster.hub import Hosts
from yia.cluster.link import VERSION, Link, policy
from yia.cluster.worker import Worker
from yia.settings import Settings, worker_environment

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
async def hub(app, monkeypatch):
    a = app
    for key in tuple(os.environ):
        if key.startswith(("YIA_", "TELEGRAM_")):
            monkeypatch.delenv(key)
    a.settings = a.ui.settings = replace(
        a.settings, mode="hub", host="main", pair_owner=100, hub_port=0
    )
    a.root = a.tmp_path / "hub"
    a.client = a.tmp_path / "client"
    a.hosts = a.ui.hosts
    await a.hosts.start(a.root)
    a.port = a.hosts.server.sockets[0].getsockname()[1]
    try:
        yield a
    finally:
        await a.hosts.close()


async def dm(a, text):
    await a.ui.dispatch(message(text))
    return a.bot.send_message.await_args.kwargs["text"]


async def issue(a, command="/pair mac"):
    text = await dm(a, command)
    value = text.splitlines()[-1]
    assert value.startswith(pairing.PREFIX)
    return value


async def pending(a):
    async with asyncio.timeout(5):
        while not a.ui.buttons.pending:  # noqa: ASYNC110 - Wait for the remote registration request.
            await asyncio.sleep(0.01)
    return next(iter(a.ui.buttons.pending))


async def decide(a, token, decision="allow", user=100):
    update = message("approve", user, user)
    update.callback_query = NS(
        message=update.message, data=f"{token}:{decision}", answer=AsyncMock()
    )
    await a.ui.dispatch(update)


async def register(a):
    value = await issue(a)
    task = asyncio.create_task(join.enroll(value, a.client))
    await decide(a, await pending(a))
    assert await asyncio.wait_for(task, 3) == "mac"
    profile = json.loads((a.client / "worker.json").read_text())
    assert value not in str(profile) and "TELEGRAM_BOT_TOKEN" not in profile
    return Settings.load(worker_environment({}, profile))


async def login(a, cfg):
    ctx, expected = tls.worker_context(a.client)
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", a.port, ssl=ctx, server_hostname=tls.SERVER_NAME
    )
    link = Link(reader, writer)
    try:
        assert link.peer == expected
        await link.send(version=VERSION, host=cfg.host, policy=policy(cfg))
        assert (await link.receive())["version"] == VERSION
        return link
    except BaseException:
        await link.close()
        raise


async def test_installed_worker_inherits_hub_port_and_group_on_join_and_restart(hub, monkeypatch):
    a = hub
    a.settings = a.ui.settings = replace(a.settings, group=-123, general=1, notify="-123:7")
    for example in (ROOT / "config").glob("*.example.toml"):
        shutil.copy(example, Path("config") / example.name.replace(".example.", "."))
    shutil.copy(ROOT / ".env.example", envsync.TEMPLATE)
    assert envsync.run() == 0
    env = envsync.parse(envsync.LOCAL.read_text(), envsync.LOCAL)
    env.update(YIA_MODE="worker", YIA_HOST_NAME="mac")
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    await register(a)
    monkeypatch.setattr("yia.settings.WORKER_PROFILE", a.client / "worker.json")
    cfg = Settings.load()
    assert cfg.hub_port == a.port and policy(cfg) == policy(a.settings)
    link = await login(a, cfg)
    await link.close()
    # A deliberate policy override must not silently adopt a different group.
    monkeypatch.setenv("YIA_GROUP_ID", "-456")
    monkeypatch.setenv("YIA_NOTIFY_TARGET", "100")
    assert Settings.load().group == -456


async def test_pair_hot_add_persist_unpair(hub):
    a = hub
    server = a.hosts.server
    cfg = await register(a)
    assert cfg.host == "mac" and cfg.mode == "worker" and not cfg.token
    assert cfg.hub_port == a.port and policy(cfg) == policy(a.settings)
    assert a.hosts.server is server
    assert tls.read_cert(a.root / "workers/mac.crt") == tls.read_cert(a.client / "local.crt")
    assert tls.read_cert(a.client / "hub.crt") == tls.read_cert(a.root / "local.crt")
    assert "mac" in tls.hub_context("main", a.root)[1].values()
    link = await login(a, cfg)
    try:
        assert "mac · 온라인" in await dm(a, "/hosts")
        assert "[mac]" in await dm(a, "/host mac")
        assert "등록 해제" in await dm(a, "/unpair mac")
        async with asyncio.timeout(2):
            assert await link.reader.read() == b""
    finally:
        await link.close()
    assert not a.hosts.peers and not a.hosts.certs
    assert not (a.root / "workers/mac.crt").exists()
    assert "등록 해제" in await dm(a, "private")
    assert not a.fake.history
    with pytest.raises(OSError):
        await login(a, cfg)
    with pytest.raises((EOFError, OSError)):
        await Worker(cfg, a.service, a.router).refresh(a.client)
    assert not a.hosts.certs


async def test_owner_dm_only_and_replay(hub, caplog):
    a = hub
    await a.ui.dispatch(message("/pair", 101, 101))
    await a.ui.dispatch(message("/pair@yia_bot", 100, -123, 5))
    assert not a.bot.send_message.called and not a.hosts.pairing.invite
    value = await issue(a)
    task = asyncio.create_task(join.enroll(value, a.client))
    token = await pending(a)
    await decide(a, token, user=101)
    assert not task.done() and not a.hosts.certs
    with pytest.raises((EOFError, OSError)):
        await join.enroll(value, a.tmp_path / "replay")
    await decide(a, token, "deny")
    with pytest.raises(PermissionError):
        await task
    assert not a.hosts.certs and not (a.client / "hub.crt").exists()
    assert not a.ui.buttons.pending and value not in caplog.text
    await decide(a, token)
    assert not a.hosts.certs


async def test_invalid_invitation_expiry_and_panic(hub, monkeypatch):
    a = hub
    first = await issue(a)
    second = await issue(a)
    assert not a.hosts.pairing.consume(first, "mac")
    assert not a.hosts.pairing.consume(second, "other")
    assert a.hosts.pairing.invite
    a.hosts.pairing.invite = replace(a.hosts.pairing.invite, expires=0)
    with pytest.raises((OSError, EOFError)):
        await join.enroll(second, a.client)
    monkeypatch.setattr("socket.gethostname", lambda: "Mac.lan")
    value = await issue(a, "/pair")
    task = asyncio.create_task(join.enroll(value, a.client))
    await pending(a)
    await dm(a, "/panic")
    with pytest.raises((EOFError, OSError)):
        await asyncio.wait_for(task, 2)
    assert not a.hosts.certs and not a.ui.buttons.pending
    assert "비상" in await dm(a, "/pair")


async def test_wrong_hub_key_never_sends_invitation(hub):
    a = hub
    value = await issue(a)
    addr, port, name, pin = pairing.decode(value)
    bad = pairing.code(addr, port, name, bytes(32))
    with pytest.raises(ValueError, match="공개 키"):
        await join.enroll(bad, a.client)
    assert a.hosts.pairing.consume(value, "mac")
    assert not a.ui.buttons.pending


def age(root):
    key = serialization.load_pem_private_key((root / "local.key").read_bytes(), password=None)
    cert = tls.issue(key, datetime.now(UTC) - timedelta(days=370))
    tls.atomic_write(root / "local.crt", cert.public_bytes(serialization.Encoding.PEM))


async def test_both_certificates_renew_without_repair(hub):
    a = hub
    cfg = await register(a)
    before = [tls.read_cert(root / "local.crt") for root in (a.root, a.client)]
    for root in (a.root, a.client):
        age(root)
    # Use expired certificates on both sides, as after an extended shutdown.
    old_hub = tls.read_cert(a.root / "local.crt")
    old_worker = tls.read_cert(a.client / "local.crt")
    (a.client / "hub.crt").write_bytes((a.root / "local.crt").read_bytes())
    a.hosts.pairing.update("mac", old_worker)
    a.hosts.pairing.refresh()
    await Worker(cfg, a.service, a.router).refresh(a.client)
    after = [tls.read_cert(root / "local.crt") for root in (a.root, a.client)]
    assert after[0] != old_hub and after[1] != old_worker
    assert list(map(tls.pin, after)) == list(map(tls.pin, before))
    assert a.hosts.certs == {after[1]: "mac"}
    assert tls.read_cert(a.client / "hub.crt") == after[0]
    link = await login(a, cfg)
    await link.close()
    assert not a.ui.buttons.pending


async def test_renew_cannot_replace_key(hub):
    a = hub
    cfg = await register(a)
    stranger = a.tmp_path / "stranger"
    tls.generate(stranger)
    (stranger / "hub.crt").write_bytes((a.client / "hub.crt").read_bytes())
    with pytest.raises((EOFError, OSError)):
        await Worker(cfg, a.service, a.router).refresh(stranger)
    assert a.hosts.certs == {tls.read_cert(a.client / "local.crt"): "mac"}
    await a.ui.dispatch(message("/unpair mac", 101, 101))
    assert a.hosts.certs
    await a.hosts.close()
    a.hosts = a.ui.hosts = Hosts(a.ui)
    await a.hosts.start(a.root)
    a.port = a.hosts.server.sockets[0].getsockname()[1]
    link = await login(a, cfg)
    await link.close()


async def test_cli_join_and_auto_start_without_env(hub):
    import sys

    from yia.health.checks import versions
    from yia.storage.sqlite import SQLite

    a = hub
    root = a.client
    (root / "config").mkdir(parents=True)
    (root / "config/persona.example.md").write_text("assistant")
    (root / "config/base_instructions.md").write_text("base")
    store = SQLite(root / "data/yia.db")
    today = datetime.now(a.settings.timezone).date().isoformat()
    store.set_state("daily", today + json.dumps(await versions(), sort_keys=True))
    store.close()
    env = {
        "HOME": str(root),
        "PATH": os.environ["PATH"],
        "CODEX_HOME": str(root / ".codex"),
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
    }

    async def command(action):
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "yia",
            action,
            cwd=root,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    value = (await issue(a)).encode()
    proc = await command("join")
    output = asyncio.create_task(proc.communicate(value + b"\n"))
    try:
        token = await pending(a)
        assert "호스트명 mac" in a.bot.send_message.await_args.kwargs["text"]
        await decide(a, token)
        stdout, stderr = await asyncio.wait_for(output, 6)
        assert proc.returncode == 0 and value not in stdout + stderr
        assert not (root / ".env").exists()
        assert value not in (root / "runtime/yia.log").read_bytes()
        async with asyncio.timeout(6):
            while "mac" not in a.hosts.peers:  # noqa: ASYNC110 - The worker is a separate process.
                await asyncio.sleep(0.05)
        assert "mac · 온라인" in await dm(a, "/hosts")
        await dm(a, "/host mac")
        assert "[mac] chat / codex" in await dm(a, "/status")
    finally:
        if proc.returncode is None:
            proc.terminate()
        await output
        stop = await command("stop")
        await asyncio.wait_for(stop.communicate(), 8)
        assert stop.returncode == 0


async def test_unauthenticated_peer_cannot_use_session_or_fetch_policy(hub):
    import ssl

    a = hub
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(a.root / "local.crt")
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", a.port, ssl=ctx, server_hostname=tls.SERVER_NAME
    )
    link = Link(reader, writer)
    try:
        async with asyncio.timeout(3):
            with pytest.raises(OSError):
                await link.send(host="mac", version=VERSION, provision=True)
                await link.receive()
    finally:
        await link.close()
    assert not a.hosts.peers and not a.ui.buttons.pending


async def test_automatic_owner_group_guard_and_code_replacement(hub):
    a = hub
    a.ui.settings = replace(a.settings, group=-123, pair_owner=None)
    await a.ui.dispatch(message("/pair@yia_bot", 100, -123, 7))
    assert not a.bot.send_message.called
    assert "YIA_PAIR_OWNER_ID" in await dm(a, "/pair")
    a.ui.settings = replace(a.ui.settings, users=frozenset({100}))
    old = await issue(a)
    assert "터미널" in await dm(a, old)
    assert not a.fake.history
    task = asyncio.create_task(join.enroll(old, a.client))
    token = await pending(a)
    new = await issue(a)
    assert new != old
    with pytest.raises((OSError, EOFError)):
        await asyncio.wait_for(task, 2)
    await decide(a, token)
    assert not a.hosts.certs and not a.ui.buttons.pending
    assert a.hosts.pairing.consume(new, "mac")


async def test_unpair_requires_reselection_if_name_is_reused(hub):
    a = hub
    cfg = await register(a)
    await dm(a, "/host mac")
    await dm(a, "/unpair mac")
    assert "등록 해제" in await dm(a, "/host")
    a.client = a.tmp_path / "replacement"
    await register(a)
    link = await login(a, cfg)
    try:
        assert "등록 해제" in await dm(a, "keep private")
        assert "[mac]" in await dm(a, "/host mac")
    finally:
        await link.close()


async def test_other_worker_stays_connected_during_pair_and_revoke(hub):
    a = hub
    cfg = await register(a)
    link = await login(a, cfg)
    original = a.hosts.peers["mac"]
    try:
        value = await issue(a, "/pair linux2")
        task = asyncio.create_task(join.enroll(value, a.tmp_path / "linux2"))
        await decide(a, await pending(a))
        assert await task == "linux2"
        await dm(a, "/unpair linux2")
        assert a.hosts.peers["mac"] is original
        await link.send(ping=True)
        assert "mac · 온라인" in await dm(a, "/hosts")
    finally:
        await link.close()
