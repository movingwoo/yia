"""Authenticated IPv4 discovery and first-joined-first-served elections."""

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import socket
import struct
import time
from dataclasses import dataclass, replace

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from yia.settings import HOST_NAME

from . import tls
from .link import VERSION, policy

log = logging.getLogger(__name__)
GROUP = "239.255.74.31"
PROTOCOL = b"yia/discovery/1"
INTERVAL = 5.0
EXPIRE = 15.0
DISCOVER = 6.0
SKEW = 30

JOIN, INFO, PULSE, REQUEST = b"J", b"I", b"P", b"?"
# Kind, instance, sequence, UTC seconds, rank, port, master flag, certificate revision.
# A pulse is just this 36-byte header plus a 12-byte nonce and 16-byte AEAD tag.
HEADER = struct.Struct("!c12sQIIH?I")
# Link version, process start time and policy digest, followed by host NUL certificate DER.
IDENTITY = struct.Struct("!BQ32s")


class ConfigurationError(ValueError):
    """Conflicting identities or Telegram access rules require operator action."""


@dataclass(frozen=True)
class Member:
    host: str
    instance: bytes
    started: int
    order: int
    address: str
    port: int
    cert: bytes
    revision: int = 0

    def priority(self):
        return (self.order, self.started, self.host, self.instance)


class Discovery(asyncio.DatagramProtocol):
    def __init__(self, cfg, certificate):
        self.cfg = cfg
        self.cipher = AESGCM(hmac.digest(cfg.token.encode(), PROTOCOL, "sha256"))
        self.rules = hashlib.sha256(
            json.dumps(policy(cfg), separators=(",", ":")).encode()
        ).digest()
        self.me = Member(
            cfg.host,
            secrets.token_bytes(12),
            time.time_ns(),
            0,
            cfg.hub_address,
            cfg.hub_port,
            certificate,
        )
        self.destinations = cfg.peers or ((GROUP, cfg.hub_port),)
        self.transport = None
        self.members = {}
        self.seen = {}
        self.expires = {}
        self.retired = {}
        self.sequence = 0
        self.ready = time.monotonic() + DISCOVER
        self.blocked = None
        self.master = False
        self.conflict = False
        self.changed = asyncio.Event()
        self.announced = None
        self.next_pulse = 0.0

    async def open(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setblocking(False)
            if self.cfg.peers:
                sock.bind((self.cfg.hub_address, self.cfg.hub_port))
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                sock.bind(("", self.cfg.hub_port))
                interface = socket.inet_aton(self.cfg.hub_address)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, interface)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                sock.setsockopt(
                    socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + interface
                )
            self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: self, sock=sock
            )
            self.ready = time.monotonic() + DISCOVER
        except BaseException:
            sock.close()
            raise

    def packet(self, kind=INFO, target=b""):
        self.sequence += 1
        node = self.me
        data = HEADER.pack(
            kind,
            node.instance,
            self.sequence,
            int(time.time()),
            node.order,
            node.port,
            self.master,
            node.revision,
        )
        if kind in (JOIN, INFO):
            data += IDENTITY.pack(VERSION, node.started, self.rules)
            data += node.host.encode("ascii") + b"\0" + node.cert
        elif kind == REQUEST:
            data += target
        nonce = secrets.token_bytes(12)
        return nonce + self.cipher.encrypt(nonce, data, PROTOCOL)

    def renew(self, certificate):
        if certificate != self.me.cert:
            tls.verify(certificate, self.me.cert)
            self.me = replace(self.me, cert=certificate, revision=self.me.revision + 1)

    def announce(self):
        if self.conflict:
            return
        if not self.announced or self.announced[0].instance != self.me.instance:
            kind = JOIN
        elif self.announced[0].revision != self.me.revision:
            kind = INFO
        else:
            kind = PULSE
        packet = self.packet(kind)
        for destination in self.destinations:
            self.transport.sendto(packet, destination)
        self.announced = (self.me, self.master)
        self.next_pulse = time.monotonic() + INTERVAL

    def schedule(self):
        """Announce only on a state transition or heartbeat deadline, even if woken early."""
        if self.conflict:
            return time.monotonic() + INTERVAL
        if self.announced != (self.me, self.master) or time.monotonic() >= self.next_pulse:
            self.announce()
        deadline = min(self.expires.values(), default=self.next_pulse)
        if not self.me.order:
            deadline = min(deadline, self.ready)
        return min(deadline, self.next_pulse)

    def reply(self, addr, kind, target=b""):
        if not self.transport or (self.conflict and kind != REQUEST):
            return
        # Multiple loopback instances can share a multicast port during local testing.
        if not self.cfg.peers and addr[0] == self.cfg.hub_address:
            addr = (GROUP, self.cfg.hub_port)
        self.transport.sendto(self.packet(kind, target), addr)

    def datagram_received(self, data, addr):
        if not 28 <= len(data) <= 4096 or (self.cfg.peers and addr not in self.cfg.peers):
            return
        try:
            payload = self.cipher.decrypt(data[:12], data[12:], PROTOCOL)
            if payload.startswith(b"["):
                # A legacy full-state sender cannot understand compact heartbeats.
                legacy = json.loads(payload)
                if (
                    len(legacy) != 11
                    or legacy[0] != VERSION
                    or legacy[5] != addr[1]
                    or type(legacy[9]) is not int
                    or abs(int(time.time()) - legacy[9]) > SKEW
                ):
                    return
                self.blocked = "자동 승계 프로토콜이 다릅니다. 모든 기기의 YIA를 업데이트하세요."
                self.changed.set()
                return
            kind, instance, seq, stamp, order, port, master, revision = HEADER.unpack_from(payload)
            body = payload[HEADER.size :]
            if (
                instance == self.me.instance
                or instance in self.retired
                or port != addr[1]
                or abs(time.time() - stamp) > SKEW
                or seq <= self.seen.get(instance, (0, 0))[0]
                or order == 0xFFFFFFFF
            ):
                return
            old = self.members.get(instance)
            if kind == REQUEST:
                if body == self.me.instance:
                    self.seen[instance] = (seq, time.monotonic())
                    self.reply(addr, INFO)
                return
            if old and (revision < old.revision or (old.order and old.order != order)):
                return
            if kind == PULSE and not body:
                if not old or old.revision != revision or (old.address, old.port) != addr:
                    # A lost introduction or renewal must never extend a peer's lease.
                    self.seen[instance] = (seq, time.monotonic())
                    self.reply(addr, REQUEST, instance)
                    return
                node = old if old.order == order else replace(old, order=order)
            elif kind in (JOIN, INFO):
                version, started, rules = IDENTITY.unpack_from(body)
                name, _, cert = body[IDENTITY.size :].partition(b"\0")
                host = name.decode("ascii")
                if version != VERSION or not HOST_NAME.fullmatch(host):
                    return
                if old and (
                    old.host != host
                    or old.started != started
                    or (old.revision == revision and old.cert != cert)
                ):
                    return
                if not old or old.cert != cert:
                    tls.verify(cert, old.cert if old else None)
                node = Member(host, instance, started, order, addr[0], port, cert, revision)
                if kind == JOIN:
                    self.reply(addr, INFO)
                if not self.admit(node, rules):
                    self.seen[instance] = (seq, time.monotonic())
                    return
            else:
                return
        except (ValueError, TypeError, InvalidTag, struct.error, RecursionError):
            return
        self.members[instance] = node
        now = time.monotonic()
        self.seen[instance] = (seq, now)
        self.expires[instance] = now + EXPIRE
        if old != node:
            self.changed.set()
        if self.conflict and master and order:
            self.rejoin()

    def admit(self, node, rules):
        host, cert, started = node.host, node.cert, node.started
        if host == self.me.host and cert == self.me.cert and started < self.me.started:
            return False
        reason = None
        if rules != self.rules:
            reason = "같은 토큰을 사용하는 기기의 Telegram 허용 설정이 다릅니다."
        elif host == self.me.host or cert == self.me.cert:
            reason = "호스트 이름 또는 기기 인증서가 중복됩니다."
        if reason:
            # A misconfigured newcomer must not take down an established cluster.
            if not self.me.order or node.order:
                self.blocked = reason
                self.changed.set()
            log.error("cluster_rejected host=%s reason=%s", host, reason)
            return False
        for previous in list(self.members.values()):
            if previous.instance == node.instance or previous.host != host or previous.cert != cert:
                continue
            if previous.started >= started:
                return False
            self.retired[previous.instance] = time.monotonic()
            del self.members[previous.instance]
            del self.expires[previous.instance]
        return True

    def rejoin(self):
        self.retired[self.me.instance] = time.monotonic()
        self.master = self.conflict = False
        self.me = replace(
            self.me, instance=secrets.token_bytes(12), started=time.time_ns(), order=0
        )
        self.ready = time.monotonic() + DISCOVER
        self.changed.set()

    def tick(self):
        now = time.monotonic()
        for instance, deadline in list(self.expires.items()):
            if now >= deadline:
                del self.members[instance]
                del self.expires[instance]
        for instance, (_, last) in list(self.seen.items()):
            # Keep sequence numbers for at least the packet validity window.
            if now - last > SKEW * 2 + EXPIRE:
                del self.seen[instance]
        for instance, last in list(self.retired.items()):
            if now - last > SKEW * 2 + EXPIRE:
                del self.retired[instance]
        if self.blocked:
            raise ConfigurationError(self.blocked)
        if self.conflict:
            return []
        if not self.me.order and now >= self.ready:
            rank = max((node.order for node in self.members.values()), default=0) + 1
            self.me = replace(self.me, order=rank)
        nodes = [self.me, *(node for node in self.members.values() if node.order)]
        if len({n.host for n in nodes}) != len(nodes) or len({n.cert for n in nodes}) != len(nodes):
            raise ConfigurationError("호스트 이름 또는 기기 인증서가 중복됩니다.")
        if not self.me.order:
            return []
        return sorted(nodes, key=Member.priority)
