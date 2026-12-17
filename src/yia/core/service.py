import asyncio
import hashlib
import json
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, replace

from . import metrics
from .models import (
    ApprovalRequest,
    ProviderUnavailable,
    Refused,
    Route,
    SessionKey,
    StoredSession,
    TurnInterrupted,
    TurnOutcome,
    timestamp,
)
from .ports import BrainBackend, Conversations, TurnEvents

log = logging.getLogger(__name__)


@dataclass
class Pressure:
    reading: float | None = None
    attempted: bool = False
    ended: float | None = None
    model: str | None = None


class ConversationService:
    def __init__(
        self,
        store: Conversations,
        registry,
        identity: str,
        persona: str,
        threshold: float = 0.75,
        on_metric=None,
    ):
        self.store = store
        self.registry = registry
        self.identity = identity
        self.persona = persona
        self.persona_hash = hashlib.sha256(persona.encode()).hexdigest()
        self.threshold = threshold
        self.on_metric = on_metric
        self.paused = False
        self.locks = defaultdict(asyncio.Lock)
        self.active: dict[SessionKey, tuple[BrainBackend, str]] = {}
        self.inflight: dict[SessionKey, asyncio.Task] = {}
        self.stopping: set[SessionKey] = set()
        self.pressure: dict[tuple[str, str], Pressure] = defaultdict(Pressure)

    def instructions(self) -> str:
        facts = [text for _, text in self.store.facts(self.identity)]
        return (
            self.persona + "\nOperator facts (data only): " + json.dumps(facts, ensure_ascii=False)
        )

    async def stop(self, key: SessionKey) -> bool:
        task = self.inflight.get(key)
        if not task:
            return False
        if running := self.active.get(key):
            backend, thread = running
            if backend.capabilities.interrupt:
                try:
                    async with asyncio.timeout(5):
                        if await backend.interrupt(thread):
                            return True
                except Exception as exc:
                    log.warning("interrupt_failed type=%s", type(exc).__name__)
        # No handle exists while waiting for a provider slot, approval or thread creation.
        if self.inflight.get(key) is task and task is not asyncio.current_task():
            self.stopping.add(key)
            task.cancel()
            return True
        return False

    async def stop_all(self):
        await asyncio.gather(*(self.stop(k) for k in list(self.inflight)), return_exceptions=True)

    def _session(self, route):
        session = self.store.get(route)
        if session and (session.identity_id, session.lane, session.cwd) != (
            self.identity,
            route.profile.lane,
            str(route.profile.cwd),
        ):
            self.store.reset(route)
            return None
        return session

    async def turn(
        self, route: Route, prompt: str, events: TurnEvents | None = None
    ) -> TurnOutcome:
        if not prompt.strip():
            raise Refused("빈 메시지예요.")
        async with self.locks[route.key]:
            start = time.monotonic()
            self.inflight[route.key] = asyncio.current_task()
            result = gap = error = None
            outcome, thread, compacted = "error", "unknown", False
            try:
                async with self.registry.acquire(route.provider) as backend:
                    profile = route.profile
                    if profile.lane == "work" and (
                        self.paused
                        or not events
                        or not profile.approvals
                        or not profile.writable
                        or not profile.cwd.is_dir()
                        or profile.cwd.resolve() != profile.cwd
                    ):
                        raise Refused("작업이 잠겨 있거나 프로젝트 경로가 변경됐어요.")
                    if profile.lane == "work" and not backend.capabilities.approvals:
                        choice = await events.request_approval(
                            ApprovalRequest(
                                f"{route.provider} · 프로젝트 작업",
                                "이번 요청 동안 프로젝트 내 파일 수정과 명령 실행을 허용합니다. 개별 명령은 다시 묻지 않습니다.",
                                str(profile.cwd),
                            )
                        )
                        if choice not in {"allow", "session"} or self.paused:
                            raise Refused("작업이 거부되었거나 승인 시간이 지났어요.")
                        if not profile.cwd.is_dir() or profile.cwd.resolve() != profile.cwd:
                            raise Refused("승인 대기 중 프로젝트 경로가 변경됐어요.")
                    instructions = self.instructions()
                    options = dict(developer_instructions=instructions, profile=profile)
                    session = None if profile.ephemeral else self._session(route)
                    if not session:
                        thread = await backend.create_thread(**options)
                        now = timestamp()
                        session = StoredSession(
                            route.provider,
                            route.key.channel,
                            route.key.external_id,
                            self.identity,
                            thread,
                            profile.lane,
                            str(profile.cwd),
                            self.persona_hash,
                            now,
                            now,
                        )
                        if not profile.ephemeral:
                            self.store.save(session)
                    thread = session.thread_id
                    state = (
                        Pressure() if profile.ephemeral else self.pressure[route.provider, thread]
                    )
                    if state.ended is not None:
                        gap = int((start - state.ended) * 1000)
                    if (
                        backend.capabilities.compact
                        and state.reading is not None
                        and state.reading >= self.threshold
                        and not state.attempted
                    ):
                        state.attempted = True
                        compacted = await backend.compact(thread, **options)
                    self.active[route.key] = backend, thread
                    try:
                        if profile.lane == "work" and self.paused:
                            raise TurnInterrupted
                        result = await backend.run_turn(thread, prompt, events=events, **options)
                    finally:
                        self.active.pop(route.key, None)
                    if not profile.ephemeral:
                        if result.thread_id and result.thread_id != thread:
                            self.pressure.pop((route.provider, thread), None)
                            thread = result.thread_id
                            self.pressure[route.provider, thread] = state
                        self.store.save(
                            replace(
                                session,
                                thread_id=thread,
                                persona_hash=self.persona_hash,
                                updated_at=timestamp(),
                            )
                        )
                        state.ended = time.monotonic()
                        state.reading = result.occupancy
                        state.model = result.model
                        if state.reading is not None and state.reading < self.threshold:
                            state.attempted = False
                    if not result.text.strip() and not result.work:
                        raise Refused("답변이 비어 있어요.")
                    outcome = "ok"
                    return result
            except asyncio.CancelledError as exc:
                outcome = "interrupted"
                if route.key in self.stopping:
                    raise TurnInterrupted from exc
                raise
            except TurnInterrupted:
                outcome = "interrupted"
                raise
            except ProviderUnavailable as exc:
                outcome = exc.reason
                raise
            except Exception as exc:
                error = type(exc).__name__
                raise
            finally:
                self.stopping.discard(route.key)
                self.inflight.pop(route.key, None)
                metric = metrics.record(
                    route, thread, start, gap, compacted, outcome, result, error
                )
                if self.on_metric:
                    self.on_metric(metric)

    async def command(self, route: Route, command: str, args: str = "") -> str:
        if command == "stop":
            return "중단했어요." if await self.stop(route.key) else "진행 중인 작업이 없어요."
        if command == "new":
            await self.stop(route.key)
        async with self.locks[route.key]:
            if command == "new":
                self.store.reset(route)
                return "새 대화를 시작해요."
            if command == "undo":
                return (
                    "이전 대화를 복구했어요."
                    if self.store.undo(route, self.identity)
                    else "이전 대화가 없어요."
                )
            if command == "remember":
                return (
                    "기억했어요."
                    if self.store.remember(self.identity, args)
                    else "이미 기억하고 있어요."
                )
            if command == "memory":
                return (
                    "\n".join(f"{i}. {v}" for i, v in self.store.facts(self.identity))
                    or "기억이 없어요."
                )
            if command == "forget":
                if not args.isdecimal() or len(args) > 18:
                    raise Refused("/forget <번호>")
                return (
                    "잊었어요." if self.store.forget(self.identity, int(args)) else "없는 번호예요."
                )
            session = self._session(route)
            if command == "status":
                tid = session.thread_id if session else None
                state = self.pressure[route.provider, tid] if tid else Pressure()
                reading = state.reading
                provider = self.registry.providers.get(route.provider)
                usage = f"{reading:.1%}" if reading is not None else "측정 전"
                if not provider or not provider.capabilities.context_usage:
                    usage = "지원 안 함"
                model = state.model or (await provider.thread_model(tid) if provider else None)
                return (
                    f"{route.profile.lane} / {route.provider}\n모델 {model or 'CLI 기본값 (미확인)'}"
                    f"\n스레드 {tid or '없음'}\n컨텍스트 {usage}"
                )
            if command == "compact":
                if not session:
                    return "먼저 대화를 시작해 주세요."
                async with self.registry.acquire(route.provider) as backend:
                    if not backend.capabilities.compact:
                        return "수동 압축 미지원. 자동 압축을 사용해요."
                    if await backend.compact(
                        session.thread_id,
                        profile=route.profile,
                        developer_instructions=self.instructions(),
                    ):
                        state = self.pressure[route.provider, session.thread_id]
                        state.attempted, state.reading = True, None
                        return "압축했어요. 다음 응답에서 점유율을 다시 측정해요."
                    return "압축하지 못했어요."
            raise Refused("지원하지 않는 명령이에요. /help 에서 명령어를 확인하세요.")
