"""Single-use invitations and certificate maintenance on a separate TLS protocol."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import ssl
import time
from dataclasses import dataclass

from telegram import MessageEntity

from yia.core.models import SessionKey
from yia.settings import HOST_NAME

from . import tls
from .link import Link

log = logging.getLogger(__name__)
TTL = 300
PREFIX = "YIA1-"


def code(address, port, host, pin):
    # The invitation pins the hub key before any application data is sent.
    data = pin + secrets.token_bytes(24) + port.to_bytes(2) + f"{address}\n{host}".encode()
    return PREFIX + base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode(value):
    if not value.startswith(PREFIX) or len(value) > 600:
        raise ValueError
    encoded = value[len(PREFIX) :]
    data = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    address, host = data[58:].decode().split("\n")
    port = int.from_bytes(data[56:58])
    if (
        not address
        or not port
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,253}", address)
        or (host and not HOST_NAME.fullmatch(host))
    ):
        raise ValueError
    return address, port, host, data[:32]


async def write_frame(writer, **fields):
    data = json.dumps(fields, ensure_ascii=False).encode()
    if len(data) > 4096:
        raise ValueError
    writer.write(len(data).to_bytes(2) + data)
    await writer.drain()


async def read_frame(reader):
    size = int.from_bytes(await reader.readexactly(2))
    if not 0 < size <= 4096:
        raise ValueError
    packet = json.loads(await reader.readexactly(size))
    if not isinstance(packet, dict):
        raise ValueError
    return packet


@dataclass(frozen=True)
class Invitation:
    owner: int
    digest: bytes
    host: str
    expires: float


class Pairing:
    def __init__(self, hosts, root):
        self.hosts, self.root = hosts, root
        self.ui = hosts.ui
        self.invite = None
        self.pending = None
        self.current, hosts.certs = tls.hub_context(self.ui.settings.host, root)

    def listener(self):
        # Only enrollment accepts connections without a client certificate. The
        # session handler separately requires a verified, currently registered peer.
        ctx = tls.context(True, self.root)
        ctx.verify_mode = ssl.CERT_OPTIONAL
        ctx.set_alpn_protocols([tls.ENROLL])

        def select(connection, name, original):
            if name != tls.SERVER_NAME:
                return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
            connection.context = self.current

        ctx.sni_callback = select
        return ctx

    def reset(self):
        self.invite = None
        if self.pending:
            self.pending.cancel()
            self.pending = None

    def refresh(self):
        if tls.ensure_local(self.root):
            self.current = tls.session_context(self.root, self.hosts.certs)
            log.info("hub_certificate_renewed")

    def update(self, name, der):
        if not HOST_NAME.fullmatch(name) or name == self.ui.settings.host:
            raise ValueError
        updated = {d: n for d, n in self.hosts.certs.items() if n != name}
        path = self.root / "workers" / f"{name}.crt"
        if der is not None:
            identity = tls.pin(der)
            if identity == tls.pin(tls.read_cert(self.root / "local.crt")) or any(
                tls.pin(d) == identity for d in updated
            ):
                raise ValueError("중복 인증서")
            updated[der] = name
        # Prepare the next TLS context before committing any change. No await
        # separates the on-disk update from the change in admission policy.
        ctx = tls.session_context(self.root, updated)
        if der is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            tls.atomic_write(path, ssl.DER_cert_to_PEM_cert(der).encode())
        self.current, self.hosts.certs = ctx, updated

    async def command(self, key, user, command, name):
        cfg = self.ui.settings
        owner = cfg.pair_owner or (min(cfg.users) if len(cfg.users) == 1 else None)
        if owner is None:
            await self.ui.send(key, "허브에서 YIA_PAIR_OWNER_ID를 설정해 주세요.")
            return
        if owner != user:
            return
        if command == "unpair":
            if name not in self.hosts.certs.values():
                await self.ui.send(key, "등록된 워커 이름을 지정하세요. /unpair mac")
                return
            self.reset()
            self.update(name, None)
            self.hosts.finish_wake(name)
            if remote := self.hosts.peers.pop(name, None):
                remote.link.disconnect()
            self.ui.router.store.disable_host(name)
            await self.ui.send(key, f"[{name}] 등록 해제. /host 로 서버를 다시 선택하세요.")
            return
        if self.ui.service.paused:
            await self.ui.send(key, "비상 중단 상태에서는 서버를 등록할 수 없어요.")
            return
        if name and (
            not HOST_NAME.fullmatch(name) or name in {cfg.host, *self.hosts.certs.values()}
        ):
            await self.ui.send(key, "사용할 수 없는 서버 이름이에요. /pair 또는 /pair mac")
            return
        address = cfg.hub_public_address or cfg.hub_address
        port = self.hosts.server.sockets[0].getsockname()[1]
        if address in {"0.0.0.0", "::"} or not re.fullmatch(r"[A-Za-z0-9._:-]{1,253}", address):
            await self.ui.send(key, "워커가 접근할 주소를 YIA_HUB_PUBLIC_ADDRESS에 설정해 주세요.")
            return
        self.reset()
        value = code(address, port, name, tls.pin(tls.read_cert(self.root / "local.crt")))
        self.invite = Invitation(
            user, hashlib.sha256(value.encode()).digest(), name, time.monotonic() + TTL
        )
        prompt = (
            "워커에서 yia join 실행 후 아래 코드를 입력하세요. 5분간 한 번만 사용 가능합니다.\n"
        )
        await self.ui.send(
            key, prompt + value, entities=[MessageEntity("code", len(prompt), len(value))]
        )

    def consume(self, value, name):
        invite = self.invite
        if (
            not invite
            or time.monotonic() >= invite.expires
            or not isinstance(value, str)
            or not hmac.compare_digest(invite.digest, hashlib.sha256(value.encode()).digest())
            or (invite.host and name != invite.host)
        ):
            return None
        self.invite = None
        return invite

    async def confirm(self, link, invite, name, system, der):
        key = SessionKey("telegram", str(invite.owner))
        remaining = invite.expires - time.monotonic()
        if remaining <= 0:
            return False
        message = f"새 서버 등록 요청\n호스트명 {name}\n운영체제 {system}\n키 지문 {tls.pin(der).hex()[:16]}"
        approval = asyncio.create_task(
            self.ui.buttons.choose(
                key,
                invite.owner,
                {"allow": "허용", "deny": "거부"},
                remaining,
                lambda markup: self.ui.send(key, message, reply_markup=markup),
            )
        )
        disconnected = asyncio.create_task(link.reader.read(1))
        try:
            await asyncio.wait([approval, disconnected], return_when=asyncio.FIRST_COMPLETED)
            return (
                not disconnected.done()
                and approval.result() == "allow"
                and time.monotonic() < invite.expires
                and not self.ui.service.paused
            )
        finally:
            approval.cancel()
            disconnected.cancel()
            await asyncio.gather(approval, disconnected, return_exceptions=True)

    async def accept(self, link):
        async with asyncio.timeout(6):
            packet = await read_frame(link.reader)
        name = packet.get("host")
        if (
            not isinstance(name, str)
            or not HOST_NAME.fullmatch(name)
            or name == self.ui.settings.host
        ):
            return
        old = next((d for d, n in self.hosts.certs.items() if n == name), None)
        renew = packet.get("action") == "renew"
        if renew:
            if not old:
                return
        else:
            if packet.get("action") != "join" or old or self.ui.service.paused:
                return
            invite = self.consume(packet.get("code"), name)
            if not invite:
                return
        der = base64.b64decode(packet["cert"], validate=True)
        tls.verify(der, old)
        if not renew:
            system = packet.get("system")
            if not isinstance(system, str) or not re.fullmatch(r"[A-Za-z0-9 ._()-]{1,64}", system):
                return
            self.pending = asyncio.current_task()
            try:
                approved = await self.confirm(link, invite, name, system, der)
            finally:
                if self.pending is asyncio.current_task():
                    self.pending = None
            if not approved or self.ui.service.paused or time.monotonic() >= invite.expires:
                await write_frame(link.writer, ok=False)
                return
        if der != old:
            self.update(name, der)
            log.info("worker_certificate host=%s renewed=%s", name, renew)
        await write_frame(link.writer, ok=True)
        if not renew:
            await self.ui.send(
                SessionKey("telegram", str(invite.owner)), f"[{name}] 등록 완료. /hosts"
            )


async def exchange(root, address, port, host, expected, *, invitation=None, system=None):
    # A fresh worker has no CA file. Authenticate the server by its invitation
    # (or previously paired) public key before writing any application bytes.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.set_alpn_protocols([tls.ENROLL])
    async with asyncio.timeout(8):
        reader, writer = await asyncio.open_connection(
            address,
            port,
            ssl=ctx,
            server_hostname=tls.SERVER_NAME,
            ssl_shutdown_timeout=2,
            limit=4096,
        )
    link = Link(reader, writer)
    try:
        if writer.get_extra_info("ssl_object").selected_alpn_protocol() != tls.ENROLL:
            raise ValueError("허브에 등록 기능이 없습니다.")
        if not hmac.compare_digest(expected, tls.pin(link.peer)):
            raise ValueError("허브 공개 키 불일치")
        path = root / "hub.crt"
        previous = tls.read_cert(path) if path.exists() else None
        tls.verify(link.peer, previous)
        cert = base64.b64encode(tls.read_cert(root / "local.crt")).decode()
        async with asyncio.timeout(TTL + 10 if invitation else 8):
            if invitation:
                await write_frame(
                    writer, action="join", host=host, cert=cert, code=invitation, system=system
                )
            else:
                await write_frame(writer, action="renew", host=host, cert=cert)
            if (await read_frame(reader)).get("ok") is not True:
                raise PermissionError("등록 거절 또는 만료")
        if previous != link.peer:
            tls.atomic_write(path, ssl.DER_cert_to_PEM_cert(link.peer).encode())
    finally:
        await link.close()
