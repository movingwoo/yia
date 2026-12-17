"""Own exactly one local role. A role change drains the old adapter first."""

import asyncio
import logging
import time
from dataclasses import replace
from pathlib import Path

from telegram.error import NetworkError

from . import discovery, tls
from .replica import Replica

log = logging.getLogger(__name__)
POLL_LIMIT = 30


class Failover:
    def __init__(self, cfg, store, create_adapter, root=tls.ROOT):
        self.cfg, self.root, self.create_adapter = cfg, Path(root), create_adapter
        tls.ensure_local(self.root)
        self.discovery = discovery.Discovery(cfg, tls.read_cert(self.root / "local.crt"))
        self.replica = Replica(cfg, store)
        self.adapter = self.task = self.leader = None
        self.checked = 0.0
        self.known = {}

    def current(self):
        return self.discovery.master and 0 <= time.time() - self.checked < discovery.EXPIRE

    async def stop_role(self):
        self.discovery.master = False
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.adapter = self.task = self.leader = None

    def start_role(self, nodes, shutdown):
        leader = self.leader = nodes[0]
        master = leader == self.discovery.me
        self.adapter = ui = self.create_adapter(not master)
        if master:
            ui.hosts.root = self.root
            ui.hosts.replica = self.replica
            ui.hosts.certs = {der: host for host, der in self.known.items() if host != leader.host}
            ui.hosts.roster(nodes)
            ui.current = self.current
            self.discovery.master = True
            self.task = asyncio.create_task(ui.poll(shutdown))
        else:
            ui.master = leader
            ui.replica = self.replica
            self.task = asyncio.create_task(ui.run(shutdown, self.root))
        log.info("role=%s master=%s", "master" if master else "slave", leader.host)

    async def run(self, shutdown):
        group = self.discovery
        await group.open()
        renew = time.monotonic() + 12 * 3600
        stop = asyncio.create_task(shutdown.wait())
        candidate = None
        candidate_since = 0.0
        self.checked = time.time()
        try:
            while not shutdown.is_set():
                now = time.monotonic()
                # A sleeping laptop must not resume an expired master role.
                stalled = not 0 <= time.time() - self.checked < discovery.EXPIRE
                if now >= renew:
                    if tls.ensure_local(self.root):
                        await self.stop_role()
                        group.me = replace(group.me, cert=tls.read_cert(self.root / "local.crt"))
                    renew = now + 12 * 3600
                if stalled and not group.conflict:
                    await self.stop_role()
                    group.rejoin()
                if self.task and self.task.done():
                    try:
                        result = self.task.result()
                    except NetworkError:
                        result = 1
                    await self.stop_role()
                    if result == 3:
                        # Never wrestle another poller for the bot. Wait for a visible master.
                        log.error("telegram_conflict waiting_for_master")
                        group.conflict = True
                    elif result == 1:
                        group.rejoin()
                        group.ready += POLL_LIMIT
                    else:
                        return result
                self.checked = time.time()
                nodes = group.tick()
                self.known.update((n.host, n.cert) for n in nodes)
                leader = nodes[0] if nodes else None
                if self.leader and self.leader != leader:
                    await self.stop_role()
                if leader != candidate:
                    candidate, candidate_since = leader, now
                # Give the other hosts a round to observe our rank and certificate.
                if leader and not self.task and now - candidate_since >= discovery.INTERVAL:
                    self.start_role(nodes, shutdown)
                if group.master:
                    if now - self.adapter.last_poll > POLL_LIMIT:
                        log.warning("master_poll_timeout yielding")
                        await self.stop_role()
                        group.rejoin()
                        group.ready += POLL_LIMIT
                    else:
                        self.adapter.hosts.roster(nodes)
                group.announce()
                waiting = [stop, self.task] if self.task else [stop]
                await asyncio.wait(
                    waiting, timeout=discovery.INTERVAL, return_when=asyncio.FIRST_COMPLETED
                )
            return 0
        finally:
            self.discovery.transport.close()
            stop.cancel()
            await asyncio.gather(stop, return_exceptions=True)
            await self.stop_role()
