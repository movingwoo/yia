"""Commands executed on the host that owns the model, files and SQLite database."""

import asyncio
import logging
import re
from collections import defaultdict
from dataclasses import replace

from yia.core.models import ProviderUnavailable, Refused, SessionKey, TurnInterrupted
from yia.health.metrics import usage_report
from yia.scheduler.jobs import Jobs
from yia.workspace import proposal

from .work import WorkEvents, mask

log = logging.getLogger(__name__)
CLEAN_CHOICES = {"cancel": "취소", "clean": "보관 기록 삭제"}


def plain(text):
    return re.sub(r"^```[\w+-]*\s*$", "", text, flags=re.MULTILINE).replace("`", "").strip()


class HostCommands:
    def __init__(self, settings, service, router):
        self.settings, self.service, self.router = settings, service, router
        self.tasks = set()
        self.queues = defaultdict(asyncio.Lock)
        self.grants = set()

    def leave(self, key):
        self.grants = {grant for grant in self.grants if grant[0] != key}

    async def panic(self):
        self.service.paused = True
        self.grants.clear()
        await self.service.stop_all()

    async def notify(self, text):
        await self.deliver(
            SessionKey("telegram", self.settings.notify), f"[{self.settings.host}] {text}"
        )

    async def ask_retry(self, route, user, text):
        registry = self.service.registry
        choices = {
            name: f"{name}로 재시도"
            for name in registry.providers
            if name != route.provider and registry.available(name)
        }
        notice = f"{route.provider} 인증 또는 한도 문제로 요청을 처리하지 못했어요."
        if not registry.available(route.provider):
            notice += " 현재 사용 불가."
        if not choices:
            await self.send(route.key, notice)
            return
        key = route.key
        selected = await self.choose(key, user, notice, choices)
        if not selected:
            return
        async with self.queues[key]:
            if self.router.resolve(key) != route:
                await self.send(key, "연결이 바뀌어 재시도를 취소했어요.")
                return
            try:
                await self.run_prompt(replace(route, provider=selected), text, user)
            except ProviderUnavailable:
                await self.send(key, f"{selected}도 사용할 수 없어요.")
            except Refused as exc:
                await self.send(key, str(exc))
            except TurnInterrupted:
                return

    async def run_prompt(self, route, text, user):
        if route.profile.browse:
            answer = await self.service.turn(route, text)
            if not answer.work:
                await self.deliver(route.key, mask(answer.text, assignments=None))
                return
            route = self.router.workspace_work(route, answer.work.folder)
            text = f"{text}\n\n대화에서 정리한 작업 범위\n{answer.work.task}"
        await self.run_turn(route, text, user)

    async def run_turn(self, route, text, user):
        events = WorkEvents(self, route, user, text) if route.profile.lane == "work" else None
        try:
            result = await self.service.turn(route, text, events)
        except Exception:
            if events and events.message:
                await events.finish("작업이 중단됐어요.")
            raise
        await self.deliver(route.key, mask(result.text) if events else result.text, events)

    async def deliver(self, key, text, events=None):
        async def send(value):
            if events:
                await events.finish(value)
            else:
                await self.send(key, value)

        if len(text) > 4096:
            summary = plain(text)[:800].rsplit("\n", 1)[0].strip() or "긴 답변"
            await send(summary + "…\n전문은 첨부 파일을 확인해 주세요.")
            await self.document(key, text)
        elif events:
            await send(plain(text) or text)
        else:
            for part in (plain(text) or text).split("\n---\n"):
                if part.strip():
                    await self.send(key, part.strip())

    async def handle(self, key, user, command, text, selected=False):
        args = text if command else ""
        if not self.router.owns(key, selected=selected) and command not in {"bind", "projects"}:
            return
        try:
            if command == "stop":
                await self.cancel_buttons(key)
                stopped = await self.service.stop(key)
                await self.send(key, "중단했어요." if stopped else "진행 중인 작업이 없어요.")
                return
            if command == "new":
                await self.cancel_buttons(key)
                await self.service.stop(key)
            lock = self.queues[key]
            if lock.locked():
                self.spawn(self.send(key, "앞 작업 끝나면 이어서 할게요."))
            async with lock:
                if command in {"bind", "unbind", "new", "undo", "use"}:
                    self.leave(key)
                    await self.cancel_buttons(key)
                if command == "projects":
                    await self.deliver(
                        key,
                        "\n".join(f"{n} · {p.provider}" for n, p in self.settings.projects.items())
                        or "등록 프로젝트 없음",
                    )
                    return
                if command in {"bind", "unbind"}:
                    await self.send(key, self.router.bind(key, args if command == "bind" else None))
                    return
                route = self.router.resolve(key, selected=selected)
                if command == "work":
                    match = re.fullmatch(r'(?:"([^"]+)"|(\S+))\s+(.+)', args, re.S)
                    if not match:
                        raise Refused("예시 /work notes-app 테스트 추가")
                    request = proposal({"folder": match[1] or match[2], "task": match[3]})
                    work = self.router.workspace_work(route, request.folder)
                    await self.run_turn(work, request.task, user)
                elif command in {"jobs", "job", "remind"}:
                    reply = Jobs(self.settings, self.router.store).command(command, args)
                    await self.deliver(key, reply)
                elif command == "usage":
                    await self.deliver(key, usage_report(self.router.store, self.settings.timezone))
                elif command == "clean":

                    async def confirm(prompt):
                        notice = (
                            f"[{self.settings.host}] {route.provider} · 현재 채팅의 보관 기록\n"
                            f"{mask(str(route.profile.cwd))}\n\n{prompt}"
                        )
                        return await self.choose(key, user, notice, CLEAN_CHOICES) == "clean"

                    await self.send(key, await self.service.clean(route, args, confirm))
                elif command == "use":
                    await self.send(key, self.router.switch(key, args))
                elif command == "model":
                    reply, models = await self.service.models(route, args)
                    reply = f"[{self.settings.host}] {route.provider}\n{reply}"
                    if models and len(models) <= 99 and len(reply) <= 4096:
                        await self.send_models(key, user, reply, models)
                    else:
                        if args:
                            self.leave(key)
                            await self.cancel_buttons(key)
                        await self.deliver(key, reply)
                elif command:
                    reply = await self.service.command(route, command, args)
                    if command == "status":
                        reply = f"[{self.settings.host}] " + reply
                        if route.profile.browse:
                            reply += f"\n탐색 경로 {route.profile.cwd}"
                            reply += "\n작업마다 승인 요청 · 폴더 내 작업 / 일반 CLI"
                            if self.settings.yolo:
                                reply += "\n폴더 내 작업의 추가 승인 생략 (YOLO)"
                        if self.service.paused:
                            reply += "\nwork 비활성화"
                        if not self.service.registry.available(route.provider):
                            reply += "\n백엔드 사용 불가"
                    await self.deliver(key, mask(reply) if route.profile.lane == "work" else reply)
                else:
                    await self.run_prompt(route, text, user)
        except TurnInterrupted:
            pass
        except Refused as exc:
            await self.send(key, str(exc))
        except ProviderUnavailable:
            if command:
                await self.send(key, "백엔드 사용 불가")
            else:
                await self.ask_retry(route, user, text)
        except Exception as exc:
            log.error("dispatch_failed type=%s", type(exc).__name__)
            await self.send(key, "처리 중 오류가 발생했어요.")

    def completed(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            log.error("delivery_failed type=%s", type(exc).__name__)

    def spawn(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.completed)
