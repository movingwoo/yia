import asyncio
import hashlib
import json
import logging
import os
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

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
DEFAULT_CLEAN_DAYS = 30


def archive_cutoff(days: int = DEFAULT_CLEAN_DAYS) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def model_key(route):
    return f"model:{route.provider}:{route.key.channel}:{route.key.external_id}"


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

    def _profile(self, route):
        # Resolve after routing, including one-off retries and temporary DM work threads.
        profile = route.profile
        if route.key.channel == "telegram" and (choice := self.store.state(model_key(route))):
            model, _, effort = choice.partition(" ")
            return replace(profile, model=model, effort=effort or None)
        return profile

    async def _model_summary(self, route, tid, default=None):
        profile = self._profile(route)
        backend = self.registry.providers.get(route.provider)
        model = profile.model
        effort = profile.reasoning_effort(backend.effort if backend else None)
        if not model and backend:
            model = self.pressure[route.provider, tid].model if tid else None
            model = model or await backend.thread_model(tid) or default
        return f"모델 {model or 'CLI 기본값 (미확인)'}\n추론 강도 {effort or 'CLI 기본값'}"

    async def list_models(self, provider: str):
        async with asyncio.timeout(15), self.registry.acquire(provider) as backend:
            return await backend.list_models()

    async def models(self, route: Route, args: str) -> tuple[str, list[str]]:
        async with self.locks[route.key]:
            session = self._session(route)
            tid = session.thread_id if session else None
            parts = args.split()
            if parts == ["default"]:
                self.store.set_state(model_key(route), None)
                if tid:
                    self.pressure[route.provider, tid].model = None
                current = await self._model_summary(route, None)
                return f"기본 모델과 추론 강도로 복구했어요.\n{current}", []
            if len(parts) > 2 or parts[:1] == ["default"]:
                raise Refused("/model <모델명> [추론 강도] 또는 /model default")
            try:
                models = await self.list_models(route.provider)
            except Exception as exc:
                log.warning(
                    "models_unavailable provider=%s type=%s", route.provider, type(exc).__name__
                )
                models = []
            if not models:
                current = await self._model_summary(route, tid)
                message = "모델 목록을 가져오지 못했어요. 로그인과 백엔드 설정을 확인하세요."
                if parts:
                    raise Refused(message)
                return f"{current}\n{message}", []
            if parts:
                item = next((m for m in models if parts[0] in (m.name, m.alias)), None)
                if item is None:
                    raise Refused("사용할 수 없는 모델이에요. /model 로 목록을 확인하세요.")
                if len(parts) == 2 and parts[1] not in item.efforts:
                    levels = ", ".join(item.efforts) or "직접 지정 불가"
                    raise Refused(f"{item.name}의 추론 강도 · {levels}")
                effort = parts[1] if len(parts) == 2 else item.default_effort
                choice = item.name + (f" {effort}" if effort else "")
                self.store.set_state(model_key(route), choice)
                return "다음 요청부터 적용해요.\n" + await self._model_summary(route, tid), []
            default = next((m.name for m in models if m.is_default), None)
            lines = [await self._model_summary(route, tid, default)]
            profile = self._profile(route)
            if profile.model and not any(
                item.name == profile.model
                and (not profile.effort or profile.effort in item.efforts)
                for item in models
            ):
                lines.append(
                    "저장한 모델 또는 추론 강도가 목록에 없어요. 다시 선택하거나 /model default 를 사용하세요."
                )
            lines.append("")
            for item in models:
                alias = f" ({item.alias})" if item.alias else ""
                efforts = " · " + ", ".join(item.efforts) if item.efforts else ""
                lines.append(f"{item.name}{alias}{efforts}")
            lines.extend(["", "/model <모델명> [추론 강도]", "/model default · 기본값 복구"])
            return "\n".join(lines), [m.name for m in models]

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
                    profile = self._profile(route)
                    if profile.lane == "work" and (
                        self.paused
                        or not events
                        or not profile.approvals
                        or not profile.writable
                        or profile.cli
                        or not profile.cwd.is_dir()
                        or profile.cwd.resolve() != profile.cwd
                    ):
                        raise Refused("작업이 잠겨 있거나 프로젝트 경로가 변경됐어요.")
                    if profile.lane == "work" and profile.dm:
                        if not profile.ephemeral or route.key.channel != "telegram":
                            raise Refused("일회성 DM 작업만 실행할 수 있어요.")
                        directory = profile.cwd.stat()
                        mode = await events.choose_work_mode()
                        if mode not in {"scoped", "cli"} or self.paused:
                            raise Refused("작업이 거부되었거나 승인 시간이 지났어요.")
                        if (
                            not profile.cwd.is_dir()
                            or profile.cwd.resolve() != profile.cwd
                            or not os.path.samestat(directory, profile.cwd.stat())
                        ):
                            raise Refused("승인 대기 중 프로젝트 경로가 변경됐어요.")
                        # The choice lives only on this ephemeral backend call, never on the route.
                        profile = replace(profile, cli=mode == "cli")
                    elif profile.lane == "work" and not backend.capabilities.approvals:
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
                    if profile.cli:
                        instructions += (
                            "\nThe user approved this one task with host filesystem and network "
                            "access. Use the installed Git and GitHub CLI for requested GitHub work. "
                            "Preserve unrelated changes. Only push or open a pull request when "
                            "explicitly requested. Write PR titles and descriptions in English. "
                            "Never reveal credentials. Report the actual result and PR URL."
                        )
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

    async def clean(
        self, route: Route, args: str, confirm: Callable[[str], Awaitable[bool]]
    ) -> str:
        try:
            if args and not (args.isascii() and args.isdecimal()):
                raise ValueError
            days = int(args) if args else DEFAULT_CLEAN_DAYS
            if days < 1:
                raise ValueError
            cutoff = archive_cutoff(days)
        except (ValueError, OverflowError):
            raise Refused(
                "사용법 /clean 또는 /clean 7 · 일수는 1 이상의 정수로 입력하세요."
            ) from None
        async with self.locks[route.key]:
            # Keep the cutoff fixed while waiting. Do not hold a SQLite transaction open.
            _, count = self.store.archive_counts(route, self.identity, cutoff)
            if not count:
                return f"보관한 지 {days}일 이상 된 기록이 없어요."
            prompt = (
                f"보관한 지 {days}일 이상 된 기록 {count}건을 YIA에서 삭제할까요?\n"
                "삭제한 기록은 /undo로 복구할 수 없어요.\n"
                "현재 대화, 저장한 기억, Telegram 메시지와 CLI 대화 파일은 유지해요."
            )
            if not await confirm(prompt):
                return "보관 기록 삭제를 취소했어요."
            self.store.clean_archives(route, self.identity, cutoff, count)
            return f"YIA 보관 기록 {count}건을 삭제했어요."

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
                model = await self._model_summary(route, tid)
                total, old = self.store.archive_counts(route, self.identity, archive_cutoff())
                return (
                    f"{route.profile.lane} / {route.provider}\n{model}"
                    f"\n스레드 {tid or '없음'}\n컨텍스트 {usage}"
                    f"\n보관 기록 {total}건 · {DEFAULT_CLEAN_DAYS}일 이상 {old}건 (/clean)"
                )
            if command == "compact":
                if not session:
                    return "먼저 대화를 시작해 주세요."
                async with self.registry.acquire(route.provider) as backend:
                    if not backend.capabilities.compact:
                        return "수동 압축 미지원. 자동 압축을 사용해요."
                    if await backend.compact(
                        session.thread_id,
                        profile=self._profile(route),
                        developer_instructions=self.instructions(),
                    ):
                        state = self.pressure[route.provider, session.thread_id]
                        state.attempted, state.reading = True, None
                        return "압축했어요. 다음 응답에서 점유율을 다시 측정해요."
                    return "압축하지 못했어요."
            raise Refused("지원하지 않는 명령이에요. /help 에서 명령어를 확인하세요.")
