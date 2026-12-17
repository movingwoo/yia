"""Exercise the actual encrypted datagrams with a deterministic monotonic clock."""

import json
import secrets
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from cryptography.hazmat.primitives import serialization

from yia.cluster import discovery, tls


@pytest.fixture
def pair(app, monkeypatch):
    clock = NS(now=0, time=time.time, time_ns=time.time_ns)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(discovery, "time", clock)
    left = ("127.0.0.1", 9841)
    right = ("127.0.0.1", 9842)

    def host(name, addr, peer):
        root = app.tmp_path / name
        tls.generate(root)
        cfg = replace(app.settings, host=name, mode="auto", hub_port=addr[1], peers=(peer,))
        group = discovery.Discovery(cfg, tls.read_cert(root / "local.crt"))
        out = []
        group.transport = NS(sendto=lambda packet, addr: out.append((packet, addr)))
        return NS(group=group, root=root, addr=addr, out=out)

    a, b = host("mac", left, right), host("linux", right, left)
    a.group.ready = 0
    a.group.tick()
    a.group.master = True
    return a, b, clock


def take(sender, receiver, kind):
    packet, addr = sender.out.pop(0)
    assert addr == receiver.addr
    payload = receiver.group.cipher.decrypt(packet[:12], packet[12:], discovery.PROTOCOL)
    assert payload[:1] == kind
    if kind == discovery.PULSE:
        assert len(packet) == 64 and len(payload) == discovery.HEADER.size
    elif kind in (discovery.INFO, discovery.JOIN):
        assert payload.endswith(sender.group.me.cert)
    return packet


def exchange(a, b):
    a.group.schedule()
    b.group.datagram_received(take(a, b, discovery.JOIN), a.addr)
    a.group.datagram_received(take(b, a, discovery.INFO), b.addr)
    assert not a.out and not b.out


def test_steady_state_only_sends_a_compact_pulse_every_five_seconds(pair):
    a, b, clock = pair
    exchange(a, b)
    for second in (5, 10, 15, 20):
        clock.now = second - 0.001
        a.group.tick()
        assert a.group.schedule() == second and not a.out
        clock.now = second
        a.group.schedule()
        pulse = take(a, b, discovery.PULSE)
        b.group.datagram_received(pulse, a.addr)
        assert b.group.members[a.group.me.instance] == a.group.me
        assert not a.out and not b.out


def test_expiry_uses_last_authenticated_pulse_and_not_local_send_time(pair):
    a, b, clock = pair
    exchange(a, b)
    clock.now = 5
    a.group.schedule()
    pulse = take(a, b, discovery.PULSE)
    b.group.datagram_received(pulse, a.addr)
    clock.now = 6
    assert b.group.tick()[0] == a.group.me
    b.group.schedule()
    clock.now = 19
    b.group.datagram_received(pulse, a.addr)
    forged = bytearray(a.group.packet(discovery.PULSE))
    forged[-1] ^= 1
    b.group.datagram_received(bytes(forged), a.addr)
    assert b.group.schedule() == 20
    clock.now = 19.999
    assert b.group.tick()[0] == a.group.me
    clock.now = 20
    assert b.group.tick() == [b.group.me]


def test_unknown_pulse_requests_identity_and_retries_after_packet_loss(pair):
    a, b, clock = pair
    a.group.schedule()
    take(a, b, discovery.JOIN)  # Lost in transit.
    for clock.now in (5, 10):
        a.group.schedule()
        pulse = take(a, b, discovery.PULSE)
        b.group.datagram_received(pulse, a.addr)
        b.group.datagram_received(pulse, a.addr)
        assert not b.group.members and not b.group.expires
        request = take(b, a, discovery.REQUEST)
        assert not b.out
    a.group.datagram_received(request, b.addr)
    a.group.datagram_received(request, b.addr)
    assert not a.group.members
    b.group.datagram_received(take(a, b, discovery.INFO), a.addr)
    assert not a.out and not b.out
    assert b.group.members[a.group.me.instance] == a.group.me


@pytest.mark.parametrize("drop_renewal", [False, True])
def test_certificate_renewal_preserves_rank_and_recovers_a_missed_announcement(pair, drop_renewal):
    a, b, clock = pair
    exchange(a, b)
    original = a.group.me
    key = serialization.load_pem_private_key((a.root / "local.key").read_bytes(), password=None)
    renewed = tls.issue(key, datetime.now(UTC) + timedelta(minutes=1))
    cert = renewed.public_bytes(serialization.Encoding.DER)
    clock.now = 2
    with pytest.raises(ValueError):
        a.group.renew(b.group.me.cert)
    a.group.renew(cert)
    a.group.schedule()
    announcement = take(a, b, discovery.INFO)
    if not drop_renewal:
        b.group.datagram_received(announcement, a.addr)
    clock.now = 7
    a.group.schedule()
    b.group.datagram_received(take(a, b, discovery.PULSE), a.addr)
    if drop_renewal:
        assert b.group.members[original.instance] == original
        assert b.group.expires[original.instance] == 15
        a.group.datagram_received(take(b, a, discovery.REQUEST), b.addr)
        b.group.datagram_received(take(a, b, discovery.INFO), a.addr)
    assert b.group.members[original.instance] == replace(original, cert=cert, revision=1)
    assert not a.out and not b.out


def test_legacy_auto_peers_block_an_incompatible_election(pair):
    a, b, _ = pair

    def legacy_packet(stamp):
        data = [1, "mac", "old", 1, 1, a.addr[1], "", [], 1, stamp, True]
        nonce = secrets.token_bytes(12)
        return nonce + a.group.cipher.encrypt(nonce, json.dumps(data).encode(), discovery.PROTOCOL)

    b.group.datagram_received(legacy_packet(int(time.time()) - 90), a.addr)
    assert not b.group.blocked
    b.group.datagram_received(legacy_packet(int(time.time())), a.addr)
    with pytest.raises(discovery.ConfigurationError, match="프로토콜"):
        b.group.tick()
