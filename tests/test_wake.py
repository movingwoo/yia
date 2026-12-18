"""Synthetic LANs only. No packets leave the test process."""

import socket
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import psutil
import pytest

from yia.cluster import tls, wake

HUB = "192.168.5.10"
WORKER = "192.168.5.11"
MAC = "02:00:01:02:03:04"
LOCAL_MAC = "02:00:01:02:03:05"


def link(local, remote):
    info = {"sockname": (local, 9000), "peername": (remote, 9001)}
    return NS(get_extra_info=info.get)


def interface(monkeypatch, name, local, mac):
    addresses = [
        NS(family=psutil.AF_LINK, address=mac),
        NS(
            family=socket.AF_INET,
            address=local,
            netmask="255.255.255.0",
            broadcast="192.168.5.255",
            ptp=None,
        ),
    ]
    monkeypatch.setattr(wake.psutil, "net_if_addrs", lambda: {name: addresses})
    monkeypatch.setattr(wake.psutil, "net_if_stats", lambda: {name: NS(isup=True)})


@pytest.fixture
def linux(tmp_path, monkeypatch):
    monkeypatch.setattr(wake, "sys", NS(platform="linux"))
    monkeypatch.setattr(wake, "Path", lambda path: tmp_path / path.lstrip("/"))
    device = tmp_path / "sys/class/net/eth0/device/power"
    device.mkdir(parents=True)
    interface(monkeypatch, "eth0", WORKER, MAC)
    return device


@pytest.mark.parametrize(
    ("enabled", "expected"), [("g", MAC), ("pug", MAC), ("d", None), ("gs", None), ("p", None)]
)
async def test_linux_requires_enabled_magic_packet(linux, monkeypatch, enabled, expected):
    monkeypatch.setattr(
        wake, "_read", lambda *args: f"Supports Wake-on: pumbg\n Wake-on: {enabled}\n"
    )
    assert await wake.discover(link(WORKER, HUB)) == expected


async def test_linux_unprivileged_fallback(linux, monkeypatch):
    def read(tool, *args):
        if tool == "ethtool":
            return "Supports Wake-on: g"
        return "id" if "device" in args else "64 (magic)"

    monkeypatch.setattr(wake, "_read", read)
    assert await wake.discover(link(WORKER, HUB)) is None
    (linux / "wakeup").write_text("enabled")
    assert await wake.discover(link(WORKER, HUB)) == MAC
    (linux / "wakeup").write_text("disabled")
    assert await wake.discover(link(WORKER, HUB)) is None
    monkeypatch.setattr(wake, "_read", lambda *args: "Wake-on: g")
    assert await wake.discover(link(WORKER, HUB)) is None


async def test_macos_requires_wired_wake_and_matches_arp(monkeypatch):
    monkeypatch.setattr(wake, "sys", NS(platform="darwin"))
    interface(monkeypatch, "en1", WORKER, MAC)
    results = {"networksetup": "Hardware Port: Wi-Fi\nDevice: en1\n", "pmset": " womp 1\n"}
    monkeypatch.setattr(wake, "_read", lambda tool, *args: results[tool])
    assert await wake.discover(link(WORKER, HUB)) is None
    results["networksetup"] = "Hardware Port: USB Ethernet\nDevice: en1\n"
    assert await wake.discover(link(WORKER, HUB)) == MAC
    results["pmset"] = " womp 0\n"
    assert await wake.discover(link(WORKER, HUB)) is None
    results["arp"] = f"? ({WORKER}) at 2:0:1:2:3:4 on en1 ifscope [ethernet]"
    assert wake._neighbor(WORKER, "en1") == MAC
    assert wake._neighbor(WORKER, "en2") is None


async def test_skip_unknown_networks_and_missing_tools(linux, monkeypatch):
    probe = Mock(side_effect=PermissionError)
    monkeypatch.setattr(wake, "_enabled", probe)
    for address in ["127.0.0.1", "10.0.0.1", "192.168.5.255", WORKER, "8.8.8.8", "::1"]:
        assert await wake.discover(link(WORKER, address)) is None
    probe.assert_not_called()
    assert await wake.discover(link(WORKER, HUB)) is None
    probe.assert_called_once()
    interface(monkeypatch, "tun0", WORKER, MAC)
    assert await wake.discover(link(WORKER, HUB)) is None
    probe.assert_called_once()


async def test_pin_local_interface_and_verify_arp_before_broadcast(linux, tmp_path, monkeypatch):
    tls.generate(tmp_path / "tls")
    cert = tls.read_cert(tmp_path / "tls/local.crt")
    tls.generate(tmp_path / "new")
    replacement = tls.read_cert(tmp_path / "new/local.crt")
    interface(monkeypatch, "eth0", HUB, LOCAL_MAC)
    arp = tmp_path / "proc/net/arp"
    arp.parent.mkdir(parents=True)
    arp.write_text(f"{WORKER} 0x1 0x2 {MAC} * eth0\n")
    writer = link(HUB, WORKER)
    for value in [
        None,
        [],
        "ff:ff:ff:ff:ff:ff",
        "00:00:00:00:00:00",
        "02:11:22:33:44:55",
        LOCAL_MAC,
    ]:
        assert await wake.discover(writer, certificate=cert, advertised=value) is None
    record = await wake.discover(writer, certificate=cert, advertised=MAC)
    assert record
    with patch.object(wake.socket, "socket") as factory:
        sock = factory.return_value.__enter__.return_value
        sock.sendto.return_value = 102
        assert not wake.send("bad data", cert)
        assert not wake.send(record, replacement)
        factory.assert_not_called()
        assert wake.send(record, cert)
        sock.bind.assert_called_once_with((HUB, 0))
        sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_DONTROUTE, 1)
        packet = bytes.fromhex("ff" * 6 + "020001020304" * 16)
        sock.sendto.assert_called_once_with(packet, ("192.168.5.255", 9))
        sock.sendto.side_effect = PermissionError
        assert not wake.send(record, cert)
        interface(monkeypatch, "eth0", HUB, "02:01:02:03:04:06")
        assert not wake.send(record, cert)
        assert sock.sendto.call_count == 2


def test_wake_pins_are_local_and_validated(app):
    from yia.settings import Settings

    values = {**app.env, "YIA_WAKE_MACS": "linux=2:0:1:2:3:4, mac=" + LOCAL_MAC}
    cfg = Settings.load(values)
    assert cfg.wake_macs == {"linux": MAC, "mac": LOCAL_MAC}
    assert MAC not in repr(cfg)
    for raw in ("missing", "bad name=" + MAC, "a=ff:ff:ff:ff:ff:ff", f"a={MAC},a={LOCAL_MAC}"):
        with pytest.raises(ValueError, match="YIA_WAKE_MACS"):
            Settings.load({**app.env, "YIA_WAKE_MACS": raw})


async def test_direct_tailscale_connection_uses_physical_lan_only(linux, tmp_path, monkeypatch):
    import json

    tls.generate(tmp_path / "tls")
    cert = tls.read_cert(tmp_path / "tls/local.crt")
    local, remote = "100.90.0.1", "100.119.0.2"
    node = {"TailscaleIPs": [remote], "Active": True, "CurAddr": f"{HUB}:41641"}
    status = {"Self": {"TailscaleIPs": [local]}, "Peer": {"key": node}}
    monkeypatch.setattr(wake.shutil, "which", lambda *a, **k: "/usr/bin/tailscale")
    monkeypatch.setattr(wake, "_read", lambda *args: json.dumps(status))
    monkeypatch.setattr(wake, "_enabled", lambda name: name == "eth0")
    writer = link(local, remote)
    assert await wake.discover(writer) == MAC

    # Reverse roles. Check the authenticated peer separately from the physical neighbor.
    node["CurAddr"] = WORKER + ":41641"
    interface(monkeypatch, "eth0", HUB, LOCAL_MAC)
    neighbor = Mock(return_value=MAC)
    monkeypatch.setattr(wake, "_neighbor", neighbor)
    record, reason = await wake.verify(writer, cert, MAC)
    assert record and reason is None
    neighbor.assert_called_once_with(WORKER, "eth0")
    with patch.object(wake.socket, "socket") as factory:
        sock = factory.return_value.__enter__.return_value
        sock.sendto.return_value = 102
        assert wake.send(record, cert)
        sock.bind.assert_called_once_with((HUB, 0))
        assert sock.sendto.call_args.args[1] == ("192.168.5.255", 9)
    for address in ("", "192.168.6.1:123", "192.168.5.255:9", "1.1.1.1:123", "[::1]:1", "bad:123"):
        node["CurAddr"] = address
        failed, hint = await wake.verify(writer, cert, MAC, MAC)
        assert failed is None and "Tailscale" in hint
    node["CurAddr"] = WORKER + ":41641"
    for change in ({"Active": False}, {"PeerRelay": "relay"}, {"TailscaleIPs": ["100.120.0.3"]}):
        status["Peer"]["key"] = node | change
        assert await wake.discover(writer, certificate=cert, advertised=MAC) is None
    assert neighbor.call_count == 1


async def test_local_pin_only_fills_missing_arp_for_authenticated_enabled_peer(
    linux, tmp_path, monkeypatch
):
    tls.generate(tmp_path / "tls")
    cert = tls.read_cert(tmp_path / "tls/local.crt")
    writer = link(HUB, WORKER)
    interface(monkeypatch, "eth0", HUB, LOCAL_MAC)
    neighbor = Mock(return_value=None)
    monkeypatch.setattr(wake, "_neighbor", neighbor)
    assert not (await wake.verify(writer, cert, MAC))[0]
    assert not (await wake.verify(writer, cert, None, MAC))[0]
    record, reason = await wake.verify(writer, cert, MAC, MAC)
    assert record and reason is None
    with patch.object(wake.socket, "socket") as factory:
        assert not wake.send(record, cert)
        assert not wake.send(record, cert, LOCAL_MAC)
        factory.assert_not_called()
        factory.return_value.__enter__.return_value.sendto.return_value = 102
        assert wake.send(record, cert, MAC)
    neighbor.return_value = "02:00:00:00:00:ef"
    assert not (await wake.verify(writer, cert, MAC, MAC))[0]
    neighbor.return_value = MAC
    assert not (await wake.verify(writer, cert, MAC, LOCAL_MAC))[0]
