"""Outbound connection from a model host. Only the current master polls Telegram."""

import asyncio
import logging
from contextvars import ContextVar

from telegram.error import TelegramError

from yia.adapters.host import HostCommands
from yia.core.models import SessionKey
from yia.core.router import coordinates

from . import pairing, tls, wake
from .link import LIMIT, VERSION, Link, policy

log = logging.getLogger(__name__)
ticket = ContextVar("delivery_ticket", default=None)


class Message:
    def __init__(self, link):
        self.link = link

    async def edit_text(self, text):
        try:
            await self.link.call("edit", ticket=ticket.get(), text=text)
        except OSError:
            raise TelegramError("진행 메시지 수정 실패") from None


class Worker(HostCommands):
    def __init__(self, settings, service, router):
        super().__init__(settings, service, router)
        self.link = None
        self.background = []
        self.master = None
        self.replica = None

    async def send(self, key, text):
        await self.link.call("send", ticket=ticket.get(), text=text)
        return Message(self.link)

    async def send_models(self, key, user, text, names):
        await self.link.call("send", ticket=ticket.get(), text=text, options=names)

    async def document(self, key, text):
        await self.link.call("document", ticket=ticket.get(), text=text)

    async def deliver(self, key, text, events=None):
        if ticket.get() is None:
            if key.external_id != self.settings.notify:
                raise ValueError("알림 대상 불일치")
            await self.link.call("notify", text=text)
        else:
            await super().deliver(key, text, events)

    async def cancel_buttons(self, key):
        await self.link.call("dismiss", ticket=ticket.get())

    async def choose(self, key, user, text, choices):
        try:
            async with asyncio.timeout(self.settings.timeout):
                value = await self.link.call(
                    "choose", ticket=ticket.get(), text=text, options=list(choices)
                )
            return value if value in choices else None
        except (OSError, TimeoutError):
            return None

    async def request(self, op, **args):
        if op == "replicate" and self.replica:
            self.replica.restore(args["snapshot"])
            self.replica.save()
            return
        if op == "panic":
            await self.panic()
            return
        key = SessionKey("telegram", args["address"])
        if op == "leave":
            self.leave(key)
            return
        if op != "execute" or args["command"] in {
            "help",
            "start",
            "host",
            "hosts",
            "wake",
            "panic",
            "pair",
            "unpair",
        }:
            raise ValueError
        chat, topic = coordinates(key)
        user = args["user"]
        if user not in self.settings.users or not (
            (chat == user and topic == 0)
            or (chat < 0 and chat == self.settings.group and topic > 0)
        ):
            raise ValueError("허용되지 않은 채팅")
        token = ticket.set(args["ticket"])
        try:
            await self.handle(key, user, args["command"], args["text"], selected=True)
        finally:
            ticket.reset(token)

    async def connected(self, link, shutdown):
        self.link = link
        tasks = [asyncio.create_task(job(shutdown)) for job in self.background]
        try:
            await link.serve(self.request)
        finally:
            self.grants.clear()
            await self.service.stop_all()
            tasks.extend(self.tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.link = None

    async def refresh(self, root):
        cfg = self.settings
        tls.ensure_local(root)
        await pairing.exchange(
            root, cfg.hub_address, cfg.hub_port, cfg.host, tls.pin(tls.read_cert(root / "hub.crt"))
        )

    async def maintain(self, root):
        while True:
            await asyncio.sleep(12 * 3600)
            try:
                await self.refresh(root)
            except (OSError, ValueError, EOFError, tls.CertificateError) as exc:
                log.warning("worker_renewal_failed type=%s", type(exc).__name__)

    async def connect(self, shutdown, root):
        cfg = self.settings
        delay = 1
        # In auto mode the election controller must announce every certificate renewal.
        refresh = self.master is None and tls.ensure_local(root)
        while not shutdown.is_set():
            link = None
            try:
                if self.master:
                    address, port = self.master.address, self.master.port
                    expected = self.master.cert
                    ctx = tls.context(False, root)
                    ctx.load_verify_locations(cadata=expected)
                else:
                    address, port = cfg.hub_address, cfg.hub_port
                    if refresh:
                        try:
                            await self.refresh(root)
                        except (OSError, ValueError, EOFError) as exc:
                            log.warning("certificate_sync_failed type=%s", type(exc).__name__)
                    ctx, expected = tls.worker_context(root)
                async with asyncio.timeout(12):
                    reader, writer = await asyncio.open_connection(
                        address,
                        port,
                        ssl=ctx,
                        server_hostname=tls.SERVER_NAME,
                        ssl_shutdown_timeout=2,
                        limit=LIMIT,
                    )
                    link = Link(reader, writer)
                    if link.peer != expected:
                        raise ValueError("허브 인증서 불일치")
                    await link.send(
                        host=cfg.host,
                        version=VERSION,
                        policy=policy(cfg),
                        wake=await wake.discover(writer),
                    )
                    welcome = await link.receive()
                    if welcome.get("version") != VERSION or type(welcome.get("paused")) is not bool:
                        raise ValueError("프로토콜 불일치")
                    if self.replica:
                        self.replica.restore(welcome["snapshot"])
                        self.replica.save()
                        pin = cfg.wake_macs.get(self.master.host)
                        result = await wake.verify(writer, link.peer, welcome.get("wake"), pin)
                        wake.remember(self.router.store, self.master.host, result)
                    self.service.paused = welcome["paused"]
                delay = 1
                log.info("worker_ready host=%s", cfg.host)
                await self.connected(link, shutdown)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                refresh = True
                log.warning("hub_disconnected type=%s retry=%ds", type(exc).__name__, delay)
            finally:
                if link:
                    await link.close()
            await asyncio.sleep(delay)
            delay = min(4 if self.master else 30, delay * 2)

    async def run(self, shutdown, root=tls.ROOT):
        connection = asyncio.create_task(self.connect(shutdown, root))
        stop = asyncio.create_task(shutdown.wait())
        tasks = [connection, stop]
        if not self.master:
            tasks.append(asyncio.create_task(self.maintain(root)))
        try:
            await asyncio.wait([connection, stop], return_when=asyncio.FIRST_COMPLETED)
            if connection.done():
                await connection
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return 0
