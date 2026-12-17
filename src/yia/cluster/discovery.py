"""Authenticated IPv4 discovery and first-joined-first-served elections."""

import asyncio
import base64
import hmac
import json
import logging
import secrets
import socket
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
INTERVAL = 2.0
EXPIRE = 10.0
DISCOVER = 4.0
SKEW = 30


class ConfigurationError(ValueError):
    """Conflicting identities or Telegram access rules require operator action."""


@dataclass(frozen=True)
class Member:
    host: str
    instance: str
    started: int
    order: int
    address: str
    port: int
    cert: bytes

    def priority(self):
        return (self.order, self.started, self.host, self.instance)


class Discovery(asyncio.DatagramProtocol):
    def __init__(self, cfg, certificate):
        self.cfg = cfg
        self.cipher = AESGCM(hmac.digest(cfg.token.encode(), PROTOCOL, "sha256"))
        self.me = Member(
            cfg.host,
            secrets.token_hex(12),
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
        self.retired = {}
        self.sequence = 0
        self.ready = time.monotonic() + DISCOVER
        self.blocked = None
        self.master = False
        self.conflict = False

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
        except BaseException:
            sock.close()
            raise

    def packet(self):
        self.sequence += 1
        node = self.me
        data = json.dumps(
            [
                VERSION,
                node.host,
                node.instance,
                node.started,
                node.order,
                node.port,
                base64.b64encode(node.cert).decode(),
                policy(self.cfg),
                self.sequence,
                int(time.time()),
                self.master,
            ],
            separators=(",", ":"),
        ).encode()
        nonce = secrets.token_bytes(12)
        return nonce + self.cipher.encrypt(nonce, data, PROTOCOL)

    def announce(self):
        if self.conflict:
            return
        packet = self.packet()
        for destination in self.destinations:
            self.transport.sendto(packet, destination)

    def datagram_received(self, data, addr):
        if not 28 <= len(data) <= 4096 or (self.cfg.peers and addr not in self.cfg.peers):
            return
        try:
            payload = self.cipher.decrypt(data[:12], data[12:], PROTOCOL)
            version, host, instance, started, order, port, encoded, rules, seq, stamp, master = (
                json.loads(payload)
            )
            if (
                version != VERSION
                or instance == self.me.instance
                or not HOST_NAME.fullmatch(host)
                or not isinstance(instance, str)
                or len(instance) != 24
                or instance in self.retired
                or not all(type(n) is int for n in (seq, stamp, started, order, port))
                or order < 0
                or port != addr[1]
                or abs(time.time() - stamp) > SKEW
                or seq <= self.seen.get(instance, (0, 0))[0]
            ):
                return
            cert = base64.b64decode(encoded, validate=True)
            old = self.members.get(instance)
            if old and (
                old.host != host or old.started != started or (old.order and old.order != order)
            ):
                return
            if not old or old.cert != cert:
                tls.verify(cert, old.cert if old else None)
            node = Member(host, instance, started, order, addr[0], port, cert)
        except (ValueError, TypeError, InvalidTag, RecursionError):
            return
        if host == self.me.host and cert == self.me.cert and started < self.me.started:
            return
        reason = None
        if rules != policy(self.cfg):
            reason = "같은 토큰을 사용하는 기기의 Telegram 허용 설정이 다릅니다."
        elif host == self.me.host or cert == self.me.cert:
            reason = "호스트 이름 또는 기기 인증서가 중복됩니다."
        if reason:
            # A misconfigured newcomer must not take down an established cluster.
            if not self.me.order or order:
                self.blocked = reason
            log.error("cluster_rejected host=%s reason=%s", host, reason)
            return
        for previous in list(self.members.values()):
            if previous.instance == instance or previous.host != host or previous.cert != cert:
                continue
            if previous.started >= started:
                return
            self.retired[previous.instance] = time.monotonic()
            del self.members[previous.instance]
        self.members[instance] = node
        self.seen[instance] = (seq, time.monotonic())
        if self.conflict and master is True and order:
            self.rejoin()

    def rejoin(self):
        self.retired[self.me.instance] = time.monotonic()
        self.master = self.conflict = False
        self.me = replace(self.me, instance=secrets.token_hex(12), started=time.time_ns(), order=0)
        self.ready = time.monotonic() + DISCOVER

    def tick(self):
        now = time.monotonic()
        for instance, (_, last) in list(self.seen.items()):
            if now - last >= EXPIRE:
                self.members.pop(instance, None)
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
