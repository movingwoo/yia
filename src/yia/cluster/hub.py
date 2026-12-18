"""One Telegram poller. Every remote reply is bound to its original request."""

import asyncio
import logging
import re
import secrets
import ssl
from collections import Counter
from dataclasses import dataclass

from yia.adapters.host import CLEAN_CHOICES
from yia.adapters.work import WORK_MODES, approval_choices
from yia.core.models import SessionKey
from yia.core.router import coordinates

from . import tls, wake
from .link import LIMIT, VERSION, Link, policy
from .pairing import PREFIX, Pairing

log = logging.getLogger(__name__)
WAKE_TIMEOUT = 90
OPTIONS = {
    **WORK_MODES,
    "codex": "codex로 재시도",
    "claude": "claude로 재시도",
}


@dataclass
class Delivery:
    key: SessionKey
    user: int
    command: str
    message: object | None = None


class Remote:
    def __init__(self, ui, name, link):
        self.ui, self.name, self.link = ui, name, link
        self.active = {}

    async def execute(self, key, user, command, text):
        ticket = secrets.token_hex(16)
        self.active[ticket] = Delivery(key, user, command)
        try:
            await self.link.call(
                "execute",
                ticket=ticket,
                address=key.external_id,
                user=user,
                command=command,
                text=text,
            )
        finally:
            self.active.pop(ticket, None)

    async def output(self, op, *, ticket=None, text="", options=None):
        # Workers never choose a Telegram recipient, message ID, callback token or file path.
        if self.ui.hosts.peers.get(self.name) is not self or not isinstance(text, str):
            raise ValueError
        if op == "notify":
            key = SessionKey("telegram", self.ui.settings.notify)
            prefix = f"[{self.name}] "
            await self.ui.deliver(key, prefix + text.removeprefix(prefix))
            return
        delivery = self.active[ticket]
        key = delivery.key
        if op == "send" and options is not None:
            if (
                delivery.command != "model"
                or not isinstance(options, list)
                or not 1 <= len(options) <= 99
                or not all(
                    isinstance(name, str) and re.fullmatch(r"[\w.\[\]-]{1,128}", name, re.ASCII)
                    for name in options
                )
            ):
                raise ValueError
            await self.ui.send_models(key, delivery.user, text, options)
        elif op == "send":
            delivery.message = await self.ui.send(key, text)
        elif op == "edit":
            await delivery.message.edit_text(text)
        elif op == "document":
            await self.ui.document(key, text)
        elif op == "dismiss":
            self.ui.buttons.cancel(key)
        elif op == "choose":
            if not options or not isinstance(options, list) or len(options) > 3:
                raise ValueError
            dm = key.external_id == str(delivery.user)
            if delivery.command == "clean":
                if options != list(CLEAN_CHOICES):
                    raise ValueError
                choices = CLEAN_CHOICES
            else:
                labels = OPTIONS | approval_choices(dm)
                choices = {k: labels[k] for k in options}
            if {"cli", "scoped"}.intersection(choices) and (
                not dm or delivery.command not in {"", "work"} or choices != WORK_MODES
            ):
                raise ValueError
            if self.ui.service.paused and {"allow", "cli", "scoped"}.intersection(choices):
                return None
            prefix = f"[{self.name}] "
            return await self.ui.choose(
                key, delivery.user, prefix + text.removeprefix(prefix), choices
            )
        else:
            raise ValueError

    async def control(self, op, **args):
        try:
            async with asyncio.timeout(8):
                await self.link.call(op, **args)
        except OSError:
            self.link.writer.close()
            log.warning("control_disconnected host=%s", self.name)


class Hosts:
    def __init__(self, ui):
        self.ui = ui
        self.peers = {}
        self.certs = {}
        self.connections = set()
        self.server = None
        self.pairing = None
        self.maintenance = None
        self.busy = Counter()
        self.switching = set()
        self.waking = {}
        self.replica = None
        self.members = []
        self._active = {}
        self._context = None
        self.root = tls.ROOT
        self._sync_lock = asyncio.Lock()

    def roster(self, members):
        """Trust only the current election's peers. Keep offline names for /hosts."""
        self.members = members
        active = {node.cert: node.host for node in members[1:]}
        if active == self._active and self._context:
            return
        self._context = tls.session_context(self.root, active)
        self._active = active
        for name, remote in list(self.peers.items()):
            if active.get(remote.link.peer) != name:
                remote.link.disconnect()
        self.certs = {
            cert: host for cert, host in self.certs.items() if host not in active.values()
        }
        self.certs.update(active)

    async def replicate(self):
        if self.replica and self.peers:
            async with self._sync_lock:
                snapshot = self.replica.snapshot()
                await asyncio.gather(
                    *(
                        remote.control("replicate", snapshot=snapshot)
                        for remote in self.peers.values()
                    )
                )

    async def start(self, root=tls.ROOT):
        cfg = self.ui.settings
        if cfg.mode == "auto":
            listener = tls.context(True, self.root)

            def select(connection, name, original):
                if name != tls.SERVER_NAME:
                    return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
                connection.context = self._context

            listener.sni_callback = select
        elif cfg.mode == "hub":
            self.pairing = Pairing(self, root)
            listener = self.pairing.listener()
        else:
            return
        self.server = await asyncio.start_server(
            self.accept,
            cfg.hub_address,
            cfg.hub_port,
            ssl=listener,
            ssl_handshake_timeout=8,
            ssl_shutdown_timeout=2,
            limit=LIMIT,
        )
        if self.pairing:
            self.maintenance = asyncio.create_task(self.maintain())
        log.info("hub_ready workers=%d", len(self.certs))

    async def maintain(self):
        while True:
            await asyncio.sleep(12 * 3600)
            try:
                self.pairing.refresh()
            except (OSError, ValueError, tls.CertificateError) as exc:
                log.error("hub_renewal_failed type=%s", type(exc).__name__)

    async def accept(self, reader, writer):
        task = asyncio.current_task()
        self.connections.add(task)
        link = Link(reader, writer)
        remote = None
        trusted = self._active if self.replica else self.certs
        name = trusted.get(link.peer)
        try:
            if writer.get_extra_info("ssl_object").selected_alpn_protocol() == tls.ENROLL:
                if self.pairing and not link.peer and len(self.connections) - len(self.peers) <= 16:
                    await self.pairing.accept(link)
                return
            if not link.peer or not name:
                return
            async with asyncio.timeout(8):
                hello = await link.receive()
                if (
                    self.certs.get(link.peer) != name
                    or hello.get("host") != name
                    or hello.get("version") != VERSION
                ):
                    log.warning("worker_rejected host=%s reason=identity_or_version", name)
                    return
                if hello.get("provision") is True:
                    if self.pairing:
                        await link.send(version=VERSION, policy=policy(self.ui.settings))
                    return
                if name in self.peers:
                    log.warning("worker_rejected host=%s reason=duplicate", name)
                    return
                if hello.get("policy") != policy(self.ui.settings):
                    log.warning("worker_rejected host=%s reason=telegram_policy", name)
                    return
                pin = self.ui.settings.wake_macs.get(name)
                check = wake.verify(writer, link.peer, hello.get("wake"), pin)
                state = {}
                if self.replica:
                    # The slave may need to wake this master after taking over.
                    result, state["wake"] = await asyncio.gather(check, wake.discover(writer))
                else:
                    result = await check
                # Discovery can yield to revocation or another connection for this name.
                if self.certs.get(link.peer) != name or name in self.peers:
                    return
                if self.replica and self._active.get(link.peer) != name:
                    return
                wake.remember(self.ui.router.store, name, result)
                remote = Remote(self.ui, name, link)
                self.peers[name] = remote
                if self.replica:
                    state["snapshot"] = self.replica.snapshot()
                await link.send(version=VERSION, paused=self.ui.service.paused, **state)
                self.finish_wake(name, "온라인. 서버가 다시 연결됐어요.")
                log.info("worker_online host=%s", name)
            await link.serve(remote.output)
        except (OSError, EOFError, ValueError, KeyError, TypeError, RecursionError) as exc:
            log.info("worker_disconnected host=%s type=%s", name, type(exc).__name__)
        finally:
            if remote and self.peers.get(name) is remote:
                del self.peers[name]
            self.connections.discard(task)
            await link.close()

    async def close(self):
        self.cancel_wakes()
        if self.server:
            self.server.close()
            if self.pairing:
                self.pairing.reset()
            connections = list(self.connections)
            if self.maintenance:
                connections.append(self.maintenance)
            for task in connections:
                task.cancel()
            await asyncio.gather(*connections, return_exceptions=True)
            await self.server.wait_closed()

    def status(self, host):
        return "온라인" if host == self.ui.settings.host or host in self.peers else "오프라인"

    def finish_wake(self, name, notice=None):
        if pending := self.waking.pop(name, None):
            timer, chats = pending
            timer.cancel()
            if notice:
                for key in chats:
                    self.ui.spawn(self.ui.send(key, f"[{name}] {notice}"))

    def cancel_wakes(self):
        for name in list(self.waking):
            self.finish_wake(name)

    def request_wake(self, key, name, *, automatic=False):
        if name == self.ui.settings.host or name in self.peers:
            return "" if automatic else f"[{name}] 이미 온라인이에요."
        cert = next((der for der, host in self.certs.items() if host == name), None)
        if not cert:
            return "등록되지 않은 서버예요. /hosts 로 확인하세요."
        if self.ui.service.paused:
            return "" if automatic else "비상 중단 상태에서는 서버를 깨울 수 없어요."
        if pending := self.waking.get(name):
            pending[1].add(key)
            return f"[{name}] 이미 깨우기 신호를 보냈어요. 연결을 기다리고 있어요."
        record = self.ui.router.store.state("wake:" + name)
        if not record:
            if automatic:
                return ""
            reason = self.ui.router.store.state("wake_reason:" + name)
            return f"[{name}] 깨우기 조건 미확인 · " + (
                reason or "두 서버가 같은 LAN에 있을 때 YIA를 다시 연결하세요. /hosts"
            )
        if not wake.send(record, cert, self.ui.settings.wake_macs.get(name)):
            return "" if automatic else f"[{name}] 현재 네트워크에서 깨우기 신호 전송에 실패했어요."
        timer = asyncio.get_running_loop().call_later(
            WAKE_TIMEOUT, self.finish_wake, name, "재연결을 확인하지 못했어요. /hosts"
        )
        self.waking[name] = (timer, {key})
        return f"[{name}] 깨우기 신호를 보냈어요. 최대 {WAKE_TIMEOUT}초 동안 연결을 확인해요."

    async def select(self, key, slot, current, target):
        local = self.ui.settings.host
        if not target:
            if current == "disabled:":
                return "선택한 서버가 등록 해제됐어요. /hosts"
            return f"[{current}] {self.status(current)} · /hosts"
        if target != local and target not in self.certs.values():
            return "등록되지 않은 서버예요. /hosts 로 확인하세요."
        if self.busy[key] or key in self.switching:
            return "진행 중인 요청이 있어요. 완료 후 전환하거나 /stop 으로 중단하세요."
        self.switching.add(key)
        try:
            if target != current:
                self.ui.buttons.cancel(key)
                self.ui.leave(key)
                if previous := self.peers.get(current):
                    await previous.control("leave", address=key.external_id)
            if target != local and target not in self.certs.values():
                return "전환 중 서버 등록이 해제됐어요. /hosts"
            if self.replica:
                self.replica.routes[key.external_id] = target
                self.replica.save()
                await self.replicate()
            else:
                self.ui.router.store.set_state(slot, target)
        finally:
            self.switching.discard(key)
        selected = f"[{target}] {self.status(target)} · 이 대화의 서버로 선택했어요."
        notice = self.request_wake(key, target, automatic=True)
        return f"{selected}\n{notice}" if notice else selected

    def accepts_topic(self, key):
        cfg = self.ui.settings
        chat, topic = coordinates(key)
        return chat > 0 or (key.external_id != cfg.notify and (topic != 1 or cfg.general == 1))

    def can_pair(self, key, user):
        cfg = self.ui.settings
        return (
            self.pairing is not None
            and key.external_id == str(user)
            and (cfg.pair_owner == user or len(cfg.users) == 1)
        )

    async def dispatch(self, key, user, command, text):
        cfg = self.ui.settings
        slot = "host:" + key.external_id
        selected = (
            self.replica.routes.get(key.external_id)
            if self.replica
            else self.ui.router.store.state(slot)
        )
        current = selected or cfg.host
        if PREFIX in text:
            await self.ui.send(key, "등록 코드는 워커 터미널에서 yia join 실행 후 입력해 주세요.")
            return
        if command in {"pair", "unpair"}:
            if key.external_id != str(user):
                return
            if self.replica:
                await self.ui.send(
                    key, "자동 모드에서는 같은 설정의 기기가 슬레이브로 자동 합류해요. /hosts"
                )
                return
            if not self.pairing:
                await self.ui.send(
                    key, "서버 등록은 허브 전용입니다. YIA_MODE=hub 설정 후 기동하세요."
                )
            else:
                await self.pairing.command(key, user, command, text)
            return
        if command == "panic":
            self.cancel_wakes()
            if self.pairing:
                self.pairing.reset()
            self.ui.buttons.cancel()
            self.ui.service.paused = True
            await asyncio.gather(
                self.ui.panic(), *(peer.control("panic") for peer in self.peers.values())
            )
            await self.ui.send(key, "모든 서버에 중단 요청. 재시작 전까지 work 비활성화.")
            return
        if not self.accepts_topic(key):
            return
        if command == "help":
            await self.ui.show_help(key, user, text)
            return
        if command in {"hosts", "start"}:
            ranks = {node.host: rank for rank, node in enumerate(self.members)}
            known = {cfg.host, *self.certs.values()}
            if self.replica and selected:
                known.add(selected)
            names = [*ranks, *sorted(known - ranks.keys())]
            lines = []
            for name in names:
                line = f"{name} · {self.status(name)}"
                if name in ranks:
                    rank = ranks[name]
                    line += f" · 슬레이브 {rank}순위" if rank else " · 마스터"
                if name == current:
                    line += " · 선택됨"
                if name in self.waking:
                    line += " · 연결 대기 중"
                elif name != cfg.host and self.ui.router.store.state("wake:" + name):
                    line += " · WoL 감지"
                elif name != cfg.host and self.ui.router.store.state("wake_reason:" + name):
                    line += " · WoL 미확인"
                lines.append(line)
            lines.append("/host <서버명> · 서버 전환")
            if self.can_pair(key, user):
                lines.append("/pair · 새 서버 등록\n/unpair <서버명> · 등록 해제")
            if command == "start":
                lines.append(
                    "/status · 현재 대화 상태\n/help · 전체 명령어와 사용 예시\n"
                    "바로 메시지를 보내면 선택한 서버에서 답해요."
                )
            await self.ui.deliver(key, "\n".join(lines))
            return
        if command == "host":
            await self.ui.send(key, await self.select(key, slot, current, text))
            return
        if command == "wake":
            await self.ui.send(key, self.request_wake(key, text or current))
            return
        if current == "disabled:":
            await self.ui.send(key, "선택한 서버가 등록 해제됐어요. /host 로 다시 선택하세요.")
            return
        if key in self.switching:
            await self.ui.send(key, "서버 전환 중이에요. 다시 보내 주세요.")
            return
        self.busy[key] += 1
        try:
            if current == cfg.host:
                await self.ui.handle(key, user, command, text, selected=bool(selected))
            elif remote := self.peers.get(current):
                try:
                    await remote.execute(key, user, command, text)
                except OSError:
                    await self.ui.send(
                        key,
                        f"[{current}] 연결 또는 요청 실패. 실행 결과를 확인하세요. 자동 재전송하지 않아요.",
                    )
            else:
                await self.ui.send(key, f"[{current}] 오프라인. 메시지를 보내지 않았어요. /hosts")
        finally:
            self.busy[key] -= 1
            if not self.busy[key]:
                del self.busy[key]
