"""Real loopback discovery and TLS. Telegram and model calls stay local."""

import asyncio
import errno
import socket
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from conftest import Fake, message
from cryptography.hazmat.primitives import serialization
from telegram.error import Conflict

from yia.adapters.telegram import TelegramAdapter
from yia.backends.factory import BackendRegistry
from yia.cluster import discovery, failover, tls
from yia.cluster.failover import Failover
from yia.cluster.replica import Replica
from yia.cluster.worker import Worker
from yia.core.router import Router
from yia.core.service import ConversationService
from yia.settings import Settings
from yia.storage.sqlite import SQLite


async def eventually(condition):
    async with asyncio.timeout(7):
        while not condition():  # noqa: ASYNC110 - observe network tasks
            await asyncio.sleep(0.01)


class LocalTelegram:
    username = "test_bot"

    def __init__(self, network, name):
        self.network, self.name = network, name

    async def __aenter__(self):
        self.network.active.add(self.name)
        self.network.owners.append(self.name)
        if len(self.network.active) > 1:
            self.network.overlap = True
        return self

    async def __aexit__(self, *args):
        self.network.active.remove(self.name)

    async def get_updates(self, *, offset, **kwargs):
        self.network.offsets[self.name] = offset
        item = await self.network.updates.get()
        if isinstance(item, Exception):
            raise item
        return [item]

    async def send_message(self, *, text, **kwargs):
        self.network.sent.append((self.name, text))


def reserve_endpoint(stack):
    # A future master needs the same port for TLS as for UDP discovery.
    for _ in range(16):
        tcp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        tcp.bind(("127.0.0.1", 0))
        udp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        try:
            udp.bind(tcp.getsockname())
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            continue
        return tcp.getsockname()
    raise RuntimeError("No free TCP/UDP loopback port")


@pytest.fixture
async def network(app, monkeypatch):
    monkeypatch.setattr(discovery, "DISCOVER", 0.16)
    monkeypatch.setattr(discovery, "INTERVAL", 0.05)
    # All hosts share one event loop here. Leave room for CI scheduling delays.
    monkeypatch.setattr(discovery, "EXPIRE", 2.0)
    names = ("mac", "linux1", "linux2")
    net = NS(active=set(), owners=[], overlap=False, offsets={}, updates=asyncio.Queue(), sent=[])
    endpoints = {}
    with ExitStack() as stack:
        for name in names:
            # Keep first-time migrations and key generation outside the election window.
            root = app.tmp_path / name
            SQLite(root / "data.db").close()
            tls.ensure_local(root / "tls")
            endpoints[name] = reserve_endpoint(stack)
    nodes = []

    def start(name):
        root = app.tmp_path / name
        store = SQLite(root / "data.db")
        cfg = replace(
            app.settings,
            host=name,
            mode="auto",
            hub_port=endpoints[name][1],
            peers=tuple(a for n, a in endpoints.items() if n != name),
        )
        router = Router(cfg, store)
        model = Fake()
        service = ConversationService(
            store, BackendRegistry({"codex": model}, {"codex": 1}), "owner", "base"
        )

        def adapter(slave):
            if slave:
                return Worker(cfg, service, router)
            return TelegramAdapter(LocalTelegram(net, name), cfg, service, router)

        control = Failover(cfg, store, adapter, root / "tls")
        stop = asyncio.Event()
        node = NS(
            control=control,
            model=model,
            stop=stop,
            task=asyncio.create_task(control.run(stop)),
            store=store,
        )
        nodes.append(node)
        return node

    async def send(uid, text):
        event = message(text)
        event.update_id = uid
        index = len(net.sent)
        await net.updates.put(event)
        await eventually(lambda: len(net.sent) > index)
        return net.sent[index]

    net.start, net.send = start, send
    try:
        yield net
    finally:
        for node in nodes:
            node.stop.set()
        try:
            await asyncio.gather(*(n.task for n in nodes if not n.task.cancelled()))
        finally:
            for node in nodes:
                node.store.close()


async def test_three_nodes_take_over_in_join_order_and_rejoin_last(network):
    n = network
    mac = n.start("mac")
    await eventually(lambda: "mac" in n.offsets)
    linux1 = n.start("linux1")
    await eventually(
        lambda: isinstance(linux1.control.adapter, Worker) and linux1.control.adapter.link
    )
    linux2 = n.start("linux2")
    await eventually(
        lambda: isinstance(linux2.control.adapter, Worker) and linux2.control.adapter.link
    )
    owner, report = await n.send(40, "/hosts")
    assert owner == "mac" and "마스터" in report and "슬레이브 2순위" in report
    assert report.index("linux1") < report.index("linux2")
    assert "선택" in (await n.send(41, "/host linux2"))[1]
    assert await n.send(42, "first") == ("mac", "answer first")
    mac.task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await mac.task
    await eventually(
        lambda: n.active == {"linux1"} and "linux2" in linux1.control.adapter.hosts.peers
    )
    assert n.offsets["linux1"] == 43
    assert "linux2" in (await n.send(43, "/host"))[1]
    assert await n.send(44, "second") == ("linux1", "answer second")
    assert [r[1] for r in linux2.model.history] == ["first", "second"]
    mac2 = n.start("mac")
    await eventually(lambda: "mac" in linux1.control.adapter.hosts.peers)
    assert n.active == {"linux1"}
    assert "마스터" in (await n.send(45, "/hosts"))[1]
    linux1.stop.set()
    await linux1.task
    await eventually(lambda: n.active == {"linux2"} and "mac" in linux2.control.adapter.hosts.peers)
    assert await n.send(46, "third") == ("linux2", "answer third")
    assert mac2.control.adapter.link
    assert n.owners == ["mac", "linux1", "linux2"] and not n.overlap


async def test_conflict_yields_instead_of_fighting_another_poller(network):
    n = network
    node = n.start("mac")
    await eventually(lambda: n.active == {"mac"})
    await n.updates.put(Conflict("another poller"))
    await eventually(lambda: node.control.discovery.conflict)
    assert not n.active
    linux = n.start("linux1")
    await eventually(lambda: n.active == {"linux1"} and "mac" in linux.control.adapter.hosts.peers)
    assert n.owners == ["mac", "linux1"] and not n.overlap


async def test_live_certificate_renewal_reconnects_both_roles(network, monkeypatch):
    monkeypatch.setattr(failover, "CERT_CHECK_INTERVAL", 0.2)
    n = network
    mac = n.start("mac")
    await eventually(lambda: "mac" in n.offsets)
    linux = n.start("linux1")
    await eventually(lambda: "linux1" in mac.control.adapter.hosts.peers)
    original = tls.ensure_local
    pending = set()

    def ensure_local(root):
        if root not in pending:
            return original(root)
        pending.remove(root)
        key = serialization.load_pem_private_key((root / "local.key").read_bytes(), password=None)
        cert = tls.issue(key, datetime.now(UTC) + timedelta(minutes=1))
        tls.atomic_write(root / "local.crt", cert.public_bytes(serialization.Encoding.PEM))
        return True

    monkeypatch.setattr(tls, "ensure_local", ensure_local)
    for node in (linux, mac):
        pending.add(node.control.root)
        await eventually(lambda current=node: current.control.discovery.me.revision == 1)
        await eventually(
            lambda: (
                isinstance(mac.control.adapter, TelegramAdapter)
                and "linux1" in mac.control.adapter.hosts.peers
                and mac.control.adapter.hosts.peers["linux1"].link.peer
                == linux.control.discovery.me.cert
                and isinstance(linux.control.adapter, Worker)
                and linux.control.adapter.link
                and linux.control.adapter.link.peer == mac.control.discovery.me.cert
            )
        )
    assert n.active == {"mac"} and not n.overlap
    assert "선택" in (await n.send(61, "/host linux1"))[1]
    assert await n.send(62, "renewed") == ("mac", "answer renewed")


@pytest.mark.parametrize(
    ("isolated_start", "conflict"), [(False, False), (True, False), (False, True)]
)
async def test_partition_heals_to_one_master(network, isolated_start, conflict):
    n = network
    mac = n.start("mac")
    await eventually(lambda: "mac" in n.offsets)
    linux = n.start("linux1")
    if not isolated_start:
        await eventually(lambda: "linux1" in mac.control.adapter.hosts.peers)
    nodes = {"mac": mac, "linux1": linux}
    for node in nodes.values():
        node.control.discovery.destinations = ()
    await eventually(lambda: n.active == set(nodes) and "linux1" in n.offsets)

    winner = "mac"
    if conflict:
        await n.updates.put(Conflict("another poller"))
        await eventually(
            lambda: (
                len(n.active) == 1
                and any(node.control.discovery.conflict for node in nodes.values())
            )
        )
        winner = next(iter(n.active))
    loser = next(iter(set(nodes) - {winner}))
    for node in nodes.values():
        node.control.discovery.destinations = node.control.cfg.peers
    await eventually(
        lambda: n.active == {winner} and loser in nodes[winner].control.adapter.hosts.peers
    )
    assert nodes[loser].control.leader.host == winner
    owner, report = await n.send(51, "/hosts")
    assert owner == winner and report.count("마스터") == report.count("슬레이브") == 1


def test_config_and_discovery_require_matching_token_and_policy(app):
    params = {
        **app.env,
        "YIA_MODE": "auto",
        "YIA_HUB_ADDRESS": "",
        "YIA_HUB_PORT": "",
        "YIA_GROUP_ID": "",
        "YIA_GENERAL_TOPIC_ID": "",
        "YIA_PEERS": "127.0.0.1,127.0.0.2:9000",
    }
    cfg = Settings.load(params)
    assert cfg.hub_address == "0.0.0.0"
    assert cfg.hub_port == 9743 and cfg.peers == (("127.0.0.1", 9743), ("127.0.0.2", 9000))
    for changes in (
        {"TELEGRAM_BOT_TOKEN": ""},
        {"YIA_PEERS": "host:invalid"},
        {"YIA_PEERS": "10.2.1.1:99999"},
    ):
        with pytest.raises(ValueError):
            Settings.load({**params, **changes})
    tls.generate(app.tmp_path / "one")
    tls.generate(app.tmp_path / "two")
    cert1 = tls.read_cert(app.tmp_path / "one/local.crt")
    cert2 = tls.read_cert(app.tmp_path / "two/local.crt")
    a = discovery.Discovery(cfg, cert1)
    b = discovery.Discovery(replace(cfg, host="mac"), cert2)
    addr = cfg.peers[0]
    packet = a.packet()
    assert cfg.token.encode() not in packet
    b.datagram_received(packet[:-1] + bytes([packet[-1] ^ 1]), addr)
    b.datagram_received(packet, ("127.0.0.3", 9743))
    b.datagram_received(discovery.Discovery(replace(cfg, token="222:other"), cert1).packet(), addr)
    assert not b.members
    b.datagram_received(packet, addr)
    assert len(b.members) == 1
    old = b.seen.copy()
    b.datagram_received(packet, addr)
    assert b.seen == old
    mismatch = discovery.Discovery(replace(cfg, users=frozenset({900})), cert1)
    b.datagram_received(mismatch.packet(), addr)
    with pytest.raises(ValueError, match="Telegram"):
        b.tick()


async def test_skip_stopped_slave_and_preserve_panic_and_offline_route(network):
    n = network
    mac = n.start("mac")
    await eventually(lambda: n.active == {"mac"})
    linux1 = n.start("linux1")
    await eventually(lambda: "linux1" in mac.control.adapter.hosts.peers)
    linux2 = n.start("linux2")
    await eventually(lambda: "linux2" in mac.control.adapter.hosts.peers)
    assert "선택" in (await n.send(50, "/host mac"))[1]
    assert "중단" in (await n.send(51, "/panic"))[1]
    linux1.stop.set()
    await linux1.task
    mac.stop.set()
    await mac.task
    await eventually(lambda: n.active == {"linux2"} and "linux2" in n.offsets)
    assert linux2.control.adapter.service.paused
    assert n.offsets["linux2"] == 52
    assert "[mac] 오프라인" in (await n.send(52, "keep on mac"))[1]
    assert not linux2.model.history
    assert n.owners == ["mac", "linux2"] and not n.overlap


async def test_simultaneous_start_converges_on_one_master(network):
    n = network
    nodes = [n.start(host) for host in ("mac", "linux1", "linux2")]
    await eventually(lambda: len(n.active) == 1 and all(node.control.adapter for node in nodes))
    master = next(node for node in nodes if node.control.discovery.master)
    await eventually(lambda: len(master.control.adapter.hosts.peers) == 2)
    assert len({node.control.leader.host for node in nodes}) == 1
    assert n.owners == [master.control.cfg.host] and not n.overlap


def test_misconfigured_newcomer_cannot_stop_master(app):
    cfg = replace(app.settings, host="mac")
    tls.generate(app.tmp_path / "master")
    tls.generate(app.tmp_path / "slave")
    master = discovery.Discovery(cfg, tls.read_cert(app.tmp_path / "master/local.crt"))
    master.ready = 0
    assert master.tick() == [master.me]
    cert = tls.read_cert(app.tmp_path / "slave/local.crt")
    for changes in ({"host": "linux", "group": -1258}, {"host": "mac"}):
        newcomer = discovery.Discovery(replace(cfg, **changes), cert)
        addr = ("127.0.0.1", cfg.hub_port)
        master.datagram_received(newcomer.packet(), addr)
        newcomer.datagram_received(master.packet(), addr)
        assert master.tick() == [master.me]
        with pytest.raises(ValueError):
            newcomer.tick()


def test_fast_restart_replaces_old_instance_and_ignores_delayed_packets(app):
    for name in ("mac", "linux1"):
        tls.generate(app.tmp_path / name)
    cfg = replace(app.settings, host="mac")
    addr = ("127.0.0.1", cfg.hub_port)
    cert = tls.read_cert(app.tmp_path / "mac/local.crt")
    mac = discovery.Discovery(cfg, cert)
    mac.ready = 0
    mac.tick()
    slave = discovery.Discovery(
        replace(cfg, host="linux1"), tls.read_cert(app.tmp_path / "linux1/local.crt")
    )
    slave.datagram_received(mac.packet(), addr)
    slave.ready = 0
    assert slave.tick() == [mac.me, slave.me]
    delayed = mac.packet()
    mac.rejoin()
    slave.datagram_received(mac.packet(), addr)
    slave.datagram_received(delayed, addr)
    assert slave.tick() == [slave.me]
    mac.datagram_received(slave.packet(), addr)
    mac.ready = 0
    assert mac.tick() == [slave.me, mac.me]


def test_saved_routes_survive_restart_and_old_offsets_expire(app):
    state = Replica(app.settings, app.store)
    state.routes["-200:2"] = "linux1"
    state.received(43)
    restored = Replica(app.settings, app.store)
    assert restored.offset() == 43
    assert restored.routes == {"-200:2": "linux1"}
    restored.updated -= 86401
    assert restored.offset() is None
    assert not Replica(replace(app.settings, token="222:other"), app.store).routes


@pytest.mark.parametrize("failure", ["sleep", "poll_timeout"])
async def test_master_yields_if_suspended_or_telegram_unreachable(network, failure):
    n = network
    mac = n.start("mac")
    await eventually(lambda: n.active == {"mac"})
    linux = n.start("linux1")
    await eventually(lambda: "linux1" in mac.control.adapter.hosts.peers)
    if failure == "sleep":
        mac.control.checked -= 60
        assert not mac.control.current()
    else:
        mac.control.adapter.last_poll -= 60
    await eventually(lambda: n.active == {"linux1"} and "linux1" in n.offsets)
    if failure == "sleep":
        await eventually(lambda: "mac" in linux.control.adapter.hosts.peers)
    assert n.owners == ["mac", "linux1"] and not n.overlap


async def test_new_master_can_wake_previous_master_using_local_verification(network, monkeypatch):
    from unittest.mock import Mock

    from yia.cluster import wake

    mac = "02:00:01:02:03:04"

    def inspect(local, peer, identity, advertised, pinned):
        if identity is None:
            return mac
        return identity if advertised == mac else None

    monkeypatch.setattr(wake, "_inspect", inspect)
    send = Mock(return_value=True)
    monkeypatch.setattr(wake, "send", send)
    first = network.start("linux1")
    await eventually(lambda: network.active == {"linux1"})
    second = network.start("mac")
    await eventually(lambda: second.store.state("wake:linux1"))
    cert = first.control.discovery.me.cert
    record = tls.pin(cert).hex()
    assert second.store.state("wake:linux1") == record
    first.stop.set()
    await first.task
    await eventually(lambda: network.active == {"mac"})
    assert "신호를 보냈어요" in (await network.send(50, "/wake linux1"))[1]
    send.assert_called_once_with(record, cert, None)
