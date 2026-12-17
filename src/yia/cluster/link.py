"""Request/reply over one authenticated stream. No queues survive a connection."""

import asyncio
import json
import logging
from contextlib import suppress
from itertools import count

log = logging.getLogger(__name__)
VERSION = 1
LIMIT = 8 * 1024 * 1024
HEARTBEAT = 10


class Link:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.peer = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        self.pending = {}
        self.handlers = {}
        self.ids = count(1)

    async def send(self, **packet):
        data = json.dumps(packet, ensure_ascii=False, allow_nan=False).encode() + b"\n"
        if len(data) > LIMIT or self.writer.is_closing():
            raise ConnectionError("연결이 닫혔거나 메시지가 너무 큽니다.")
        self.writer.write(data)
        async with asyncio.timeout(HEARTBEAT):
            await self.writer.drain()

    async def receive(self):
        async with asyncio.timeout(HEARTBEAT * 3):
            data = await self.reader.readline()
        if not data or not data.endswith(b"\n"):
            raise ConnectionError("연결 종료")
        packet = json.loads(data)
        if not isinstance(packet, dict):
            raise ValueError("잘못된 메시지")
        return packet

    async def call(self, op, **args):
        seq = next(self.ids)
        future = self.pending[seq] = asyncio.get_running_loop().create_future()
        try:
            await self.send(call=seq, op=op, args=args)
            return await future
        except asyncio.CancelledError:
            if not self.writer.is_closing():
                with suppress(OSError):
                    await self.send(cancel=seq)
            raise
        finally:
            self.pending.pop(seq, None)

    async def answer(self, seq, handler, op, args):
        try:
            result = await handler(op, **args)
            await self.send(reply=seq, result=result)
        except asyncio.CancelledError:
            if not self.writer.is_closing():
                with suppress(OSError):
                    await self.send(reply=seq, result=None)
            raise
        except Exception as exc:
            log.warning("link_request_failed type=%s", type(exc).__name__)
            try:
                await self.send(reply=seq, failed=True)
            except OSError:
                self.writer.close()

    async def keepalive(self):
        try:
            while True:
                await asyncio.sleep(HEARTBEAT)
                await self.send(ping=True)
        except OSError:
            self.writer.close()

    async def serve(self, handler):
        # Replies and interrupts must pass an in-flight turn or approval on the same socket.
        timer = asyncio.create_task(self.keepalive())
        try:
            while True:
                packet = await self.receive()
                if "ping" in packet:
                    continue
                if "reply" in packet:
                    future = self.pending.get(packet["reply"])
                    if future and not future.done():
                        if packet.get("failed"):
                            future.set_exception(ConnectionError("요청 실패"))
                        else:
                            future.set_result(packet.get("result"))
                elif "cancel" in packet:
                    if task := self.handlers.get(packet["cancel"]):
                        task.cancel()
                else:
                    seq = packet["call"]
                    if type(seq) is not int or seq in self.handlers or len(self.handlers) >= 128:
                        raise ValueError("잘못된 요청 번호 또는 과부하")
                    task = asyncio.create_task(
                        self.answer(seq, handler, packet["op"], packet["args"])
                    )
                    self.handlers[seq] = task
                    task.add_done_callback(lambda _, n=seq: self.handlers.pop(n, None))
        finally:
            self.disconnect()
            tasks = [timer, *self.handlers.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def disconnect(self):
        self.writer.close()
        for future in self.pending.values():
            if not future.done():
                future.set_exception(ConnectionError("연결 종료"))

    async def close(self):
        self.disconnect()
        with suppress(OSError):
            async with asyncio.timeout(3):
                await self.writer.wait_closed()


def policy(cfg):
    return [sorted(cfg.users), cfg.group, cfg.general, cfg.notify]
