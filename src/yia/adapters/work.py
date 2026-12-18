import hashlib
import re
import time
from contextlib import suppress

from telegram.error import TelegramError

from yia.core.models import ApprovalRequest, ToolActivity

WORK_MODES = {"scoped": "폴더 내 작업", "cli": "일반 CLI", "deny": "거부"}


def mask(text, *, assignments=True):
    if assignments:
        text = re.sub(r"(?im)^(\s*(?:export\s+)?[A-Za-z_]\w*\s*=\s*).+$", r"\1[redacted]", text)
    text = re.sub(
        r"""(?i)(["']?(?:\w*(?:token|secret|password|passwd|api[_-]?key)|authorization)["']?\s*[:=]\s*)(?:bearer\s+)?(?:["'][^"'\n]*["']|[^\s,;]+)""",
        r"\1[redacted]",
        text,
    )
    text = re.sub(
        r"(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w-]{8,}|\b\d{5,}:[\w-]{15,}",
        "[redacted]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)
    return re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[redacted]",
        text,
        flags=re.S,
    )


class WorkEvents:
    def __init__(self, adapter, route, user, prompt=""):
        self.adapter, self.route, self.user = adapter, route, user
        self.message = None
        self.updated = None
        self.scope = (route.key, route.provider, user, str(route.profile.cwd))
        self.dm = (
            route.profile.dm
            and route.profile.lane == "work"
            and route.key.channel == "telegram"
            and route.key.external_id == str(user)
        )
        self.prompt = prompt if self.dm else ""

    async def on_progress(self, activity: ToolActivity):
        if self.updated is not None and time.monotonic() - self.updated < 3:
            return
        self.updated = time.monotonic()
        text = mask(f"▶ {activity.tool} · {activity.detail}")[:200]
        with suppress(TelegramError):
            if self.message:
                await self.message.edit_text(text)
            else:
                self.message = await self.adapter.send(self.route.key, text)

    async def finish(self, text):
        if self.message:
            try:
                await self.message.edit_text(text)
                return
            except TelegramError:
                pass
        await self.adapter.send(self.route.key, text)

    async def choose_work_mode(self):
        # Never inherit an unrestricted turn from YOLO, a session grant or a previous button.
        if not self.dm or self.adapter.service.paused:
            return "deny"
        message = mask(
            f"[{self.adapter.settings.host}] {self.route.provider} · 이번 요청의 실행 권한\n"
            f"{self.route.profile.cwd}\n\n{self.prompt}\n\n"
            "폴더 내 작업 · 샌드박스에서 수정과 명령 실행. 외부 통신 차단.\n"
            "일반 CLI · 이 서버의 계정 권한으로 다른 폴더와 인증 정보에 접근하고 "
            "외부 통신, push, PR 발행까지 추가 승인 없이 할 수 있어요."
        )
        if len(message.encode("utf-16-le")) > 8000:
            await self.adapter.send(self.route.key, "승인할 내용이 너무 길어 거부했어요.")
            return "deny"
        choice = await self.adapter.choose(self.route.key, self.user, message, WORK_MODES)
        return choice if choice in WORK_MODES and not self.adapter.service.paused else "deny"

    async def request_approval(self, request: ApprovalRequest):
        if self.adapter.service.paused:
            return "deny"
        if self.dm and self.adapter.settings.yolo:
            return "allow"
        signature = hashlib.sha256(request.detail.encode()).hexdigest()
        grant = (*self.scope, request.tool, signature)
        if grant in self.adapter.grants:
            return "allow"
        message = mask(
            f"[{self.adapter.settings.host}] {request.tool}\n{request.cwd}\n{request.detail}"
            + (f"\n\n{self.prompt}" if self.prompt else "")
        )
        if len(message) > 4000:
            await self.adapter.send(self.route.key, "승인할 내용이 너무 길어 거부했어요.")
            return "deny"
        choices = {"allow": "허용", "deny": "거부", "session": "이 세션 동안 허용"}
        decision = await self.adapter.choose(self.route.key, self.user, message, choices)
        if self.adapter.service.paused:
            return "deny"
        if decision == "session":
            self.adapter.grants.add(grant)
        return decision or "deny"
