"""Best-effort wake for a paired worker on a directly connected private LAN."""

import asyncio
import json
import logging
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path

import psutil

from yia.settings import mac_address

from . import tls

PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
TAILNET = IPv4Network("100.64.0.0/10")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Interface:
    name: str
    mac: str
    broadcast: str


def _interfaces(local, peer):
    remote = IPv4Address(peer)
    if not any(remote in net for net in PRIVATE):
        return
    stats = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if name not in stats or not stats[name].isup:
            continue
        if sys.platform == "linux":
            if not (Path("/sys/class/net") / name / "device").exists():
                continue
        elif sys.platform != "darwin" or not re.fullmatch(r"en\d+", name):
            continue
        mac = next((mac_address(a.address) for a in addresses if a.family == psutil.AF_LINK), None)
        for addr in addresses:
            if addr.family != socket.AF_INET or (local and addr.address != local) or not mac:
                continue
            if addr.address == peer or not addr.netmask or not addr.broadcast or addr.ptp:
                continue
            net = IPv4Interface((addr.address, addr.netmask)).network
            if (
                any(net.subnet_of(scope) for scope in PRIVATE)
                and remote in net
                and remote not in {net.broadcast_address, net.network_address}
                and str(net.broadcast_address) == addr.broadcast
            ):
                yield addr.address, Interface(name, mac, addr.broadcast)


def _interface(local, peer):
    if not local:
        return None
    return next((lan for _, lan in _interfaces(local, peer)), None)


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


def _direct_peer(local, peer):
    # Resolve only the authenticated connection via the local daemon. Never trust
    # a LAN address supplied by a worker or guess from the list of possible endpoints.
    binary = shutil.which("tailscale", path="/usr/bin:/usr/local/bin:/opt/homebrew/bin")
    if not binary:
        return None
    status = json.loads(_read(binary, "status", "--json"))
    if local not in status["Self"]["TailscaleIPs"]:
        return None
    matches = [p for p in status["Peer"].values() if peer in p["TailscaleIPs"]]
    if len(matches) != 1 or not matches[0].get("Active") or matches[0].get("PeerRelay"):
        return None
    address, _, port = matches[0]["CurAddr"].partition(":")
    if port.isdecimal() and 0 < int(port) <= 65535:
        return str(IPv4Address(address))
    return None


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
        return mac_address(found[1]) if found else None
    try:
        entries = Path("/proc/net/arp").read_text().splitlines()
    except OSError:
        return None
    for line in entries:
        fields = line.split()
        if len(fields) == 6 and fields[0] == peer and fields[5] == name and int(fields[2], 16) & 2:
            return mac_address(fields[3])
    return None


def _inspect(local, peer, identity, offered, pinned=None):
    if IPv4Address(local) in TAILNET and IPv4Address(peer) in TAILNET:
        peer = _direct_peer(local, peer)
        candidates = list(_interfaces(None, peer)) if peer else []
        if len(candidates) != 1:
            return None
        local, lan = candidates[0]
    else:
        lan = _interface(local, peer)
        if not lan:
            return None
    if identity is None:
        return lan.mac if _enabled(lan.name) else None
    observed = _neighbor(peer, lan.name)
    # A local pin may fill an empty ARP cache. Never override conflicting evidence.
    if offered == lan.mac or (observed or pinned) != offered or (pinned and pinned != offered):
        return None
    return json.dumps(
        dict(key=identity, local=local, peer=peer, lan=asdict(lan), mac=offered, pin=pinned)
    )


async def discover(writer, *, certificate=None, advertised=None, pinned=None):
    """Worker returns its enabled MAC. Hub returns a verified, key-bound record."""
    identity = None
    if certificate is not None:
        advertised = mac_address(advertised)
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
                pinned,
            )
    except (OSError, ValueError, TypeError, KeyError, AttributeError, psutil.Error) as exc:
        log.info("wake_detection_failed type=%s", type(exc).__name__)
        return None


async def verify(writer, certificate, advertised, pinned=None):
    record = await discover(writer, certificate=certificate, advertised=advertised, pinned=pinned)
    reason = None
    if not record:
        try:
            tailnet = IPv4Address(writer.get_extra_info("peername")[0]) in TAILNET
        except ValueError:
            tailnet = False
        if not mac_address(advertised):
            reason = "상대 서버의 유선 WoL 설정과 같은 LAN 연결을 확인하세요."
        elif pinned:
            reason = "YIA_WAKE_MACS와 실제 유선 MAC 주소, 같은 LAN 연결을 확인하세요."
        else:
            reason = "상대의 LAN 주소를 검증하지 못했어요. ARP 또는 YIA_WAKE_MACS를 확인하세요."
        if tailnet:
            reason += " 양쪽 YIA 버전과 Tailscale의 LAN 직접 연결을 확인하세요."
    return record, reason


def remember(store, name, result):
    record, reason = result
    store.set_state("wake:" + name, record)
    store.set_state("wake_reason:" + name, reason)
    log.info("wake_verified host=%s available=%s", name, bool(record))


def send(record, certificate, pinned=None):
    """Re-check the local network, then emit one non-routable magic packet."""
    try:
        target = json.loads(record)
        if target["key"] != tls.pin(certificate).hex() or target.get("pin") != pinned:
            return False
        lan = _interface(target["local"], target["peer"])
        mac = mac_address(target["mac"])
        if pinned and mac != pinned:
            return False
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
