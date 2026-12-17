"""Best-effort wake for a paired worker on a directly connected private LAN."""

import asyncio
import json
import re
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path

import psutil

from . import tls

PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


@dataclass(frozen=True)
class Interface:
    name: str
    mac: str
    broadcast: str


def _mac(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}", value
    ):
        return None
    raw = bytes(int(part, 16) for part in value.split(":"))
    return raw.hex(":") if any(raw) and (raw[0] & 1) == 0 else None


def _interface(local, peer):
    source, remote = IPv4Address(local), IPv4Address(peer)
    if source == remote or not any(source in net and remote in net for net in PRIVATE):
        return None
    stats = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        if sys.platform == "linux":
            if not (Path("/sys/class/net") / name / "device").exists():
                continue
        elif sys.platform != "darwin" or not re.fullmatch(r"en\d+", name):
            continue
        mac = next((_mac(a.address) for a in addresses if a.family == psutil.AF_LINK), None)
        for addr in addresses:
            if addr.family != socket.AF_INET or addr.address != local or not mac:
                continue
            if not addr.netmask or not addr.broadcast or addr.ptp:
                continue
            net = IPv4Interface((local, addr.netmask)).network
            if (
                any(net.subnet_of(scope) for scope in PRIVATE)
                and remote in net
                and remote not in {net.broadcast_address, net.network_address}
                and str(net.broadcast_address) == addr.broadcast
            ):
                return Interface(name, mac, addr.broadcast)
    return None


def _read(*args):
    # Only local OS tools, with no inherited bot or backend credentials.
    try:
        return subprocess.run(
            args,
            check=True,
            timeout=0.6,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _enabled(name):
    if sys.platform == "darwin":
        ports = _read("networksetup", "-listallhardwareports")
        wired = re.search(rf"^Hardware Port: .*Ethernet.*\nDevice: {re.escape(name)}$", ports, re.M)
        return bool(wired and re.search(r"^\s*womp\s+1\s*$", _read("pmset", "-g", "live"), re.M))
    device = Path("/sys/class/net") / name
    if (device / "wireless").exists():
        return False
    power = device / "device/power/wakeup"
    active = power.read_text().strip() if power.exists() else None
    if active == "disabled":
        return False
    result = re.search(r"^\s*Wake-on:\s*([a-z]+)\s*$", _read("ethtool", name), re.M)
    if result:
        return "g" in result[1] and set(result[1]) <= set("pumbagf")
    # Some kernels restrict ethtool reads. Require both an active magic-packet
    # profile and a wake-enabled device before accepting the unprivileged fallback.
    if active != "enabled":
        return False
    uuid = _read("nmcli", "-g", "GENERAL.CON-UUID", "device", "show", name).strip()
    if not uuid:
        return False
    flags = _read("nmcli", "-g", "802-3-ethernet.wake-on-lan", "connection", "show", "uuid", uuid)
    return flags.strip() in {"64", "0x40"} or bool(re.search(r"\bmagic\b", flags))


def _neighbor(peer, name):
    # Match only the authenticated TCP peer. Never probe or scan the subnet.
    if sys.platform == "darwin":
        line = _read("arp", "-n", peer)
        found = re.search(rf"\({re.escape(peer)}\) at (\S+) on {re.escape(name)}\b", line)
        return _mac(found[1]) if found else None
    for line in Path("/proc/net/arp").read_text().splitlines():
        fields = line.split()
        if len(fields) == 6 and fields[0] == peer and fields[5] == name and int(fields[2], 16) & 2:
            return _mac(fields[3])
    return None


def _inspect(local, peer, identity, offered):
    lan = _interface(local, peer)
    if not lan:
        return None
    if identity is None:
        return lan.mac if _enabled(lan.name) else None
    if offered != lan.mac and _neighbor(peer, lan.name) == offered:
        return json.dumps(dict(key=identity, local=local, peer=peer, lan=asdict(lan), mac=offered))
    return None


async def discover(writer, *, certificate=None, advertised=None):
    """Worker returns its enabled MAC. Hub returns a verified, key-bound record."""
    identity = None
    if certificate is not None:
        advertised = _mac(advertised)
        if not advertised:
            return None
        identity = tls.pin(certificate).hex()
    try:
        async with asyncio.timeout(2.5):
            return await asyncio.to_thread(
                _inspect,
                writer.get_extra_info("sockname")[0],
                writer.get_extra_info("peername")[0],
                identity,
                advertised,
            )
    except (OSError, ValueError, TypeError, psutil.Error):
        return None


def send(record, certificate):
    """Re-check the local network, then emit one non-routable magic packet."""
    try:
        target = json.loads(record)
        if target["key"] != tls.pin(certificate).hex():
            return False
        lan = _interface(target["local"], target["peer"])
        mac = _mac(target["mac"])
        if not lan or asdict(lan) != target["lan"] or not mac or mac == lan.mac:
            return False
        packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_DONTROUTE, 1)
            sock.bind((target["local"], 0))
            return sock.sendto(packet, (lan.broadcast, 9)) == len(packet)
    except (OSError, ValueError, KeyError, TypeError, psutil.Error):
        return False
