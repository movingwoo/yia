import hashlib
import re
import time
from contextlib import suppress
from typing import Literal

from telegram.error import TelegramError

from yia.core.models import ApprovalRequest, ToolActivity

WORK_MODES = {"scoped": "폴더 내 작업", "cli": "일반 CLI", "deny": "거부"}

LINE_ASSIGNMENT = re.compile(r"(?im)^([ \t]*(?:export[ \t]+)?[A-Za-z_]\w*[ \t]*=[ \t]*).+$")
# Match a shell assignment's value without consuming the command or its operators.
# Quoted segments and escaped spaces belong to the same word.
SHELL_ASSIGNMENT = re.compile(
    r"""
    (?<![^\s;&|(])  # Start of a shell word
    (?:
        (?P<switch>-[a-zA-Z]*c[ \t]+) (?P<script>'[^']*'|"(?:[^"\\]|\\.)*")
      | (?=['"]?(?P<name>[A-Za-z_]\w*=))  # Also handles env "NAME=some value"
        (?: [^\s'"\\;&|<>] | \\. | '[^']*(?:'|\Z) | "(?:[^"\\]|\\.)*(?:"|\Z) )+
    )
    """,
    re.VERBOSE | re.DOTALL,
)


def _mask_shell_word(match):
    if match["name"]:
        return match["name"] + "[redacted]"
    # For sh -c 'NAME=value command', only the inner assignment is a value.
    script = match["script"]
    body = SHELL_ASSIGNMENT.sub(_mask_shell_word, script[1:-1])
    return match["switch"] + script[0] + body + script[-1]


def approval_choices(dm):
    return {
        "allow": "허용",
        "deny": "거부",
        "session": "이번 작업 동안 허용" if dm else "이 세션 동안 허용",
    }


def mask(text: str, *, assignments: Literal["line", "shell"] | None = "line") -> str:
    text = re.sub(
        r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
        "[redacted]",
        text,
        flags=re.S,
    )
    text = re.sub(
        r"""(?i)\bBearer\s+(?:"[^"\n]*"|'[^'\n]*'|[^\s'";&|<>]+)""",
        "Bearer [redacted]",
        text,
    )
    if assignments == "shell":
        text = SHELL_ASSIGNMENT.sub(_mask_shell_word, text)
    elif assignments:
        text = LINE_ASSIGNMENT.sub(r"\1[redacted]", text)
    text = re.sub(
        r"""(?i)(["']?(?:\w*(?:token|secret|password|passwd|api[_-]?key)|authorization)["']?\s*[:=]\s*)"""
        r"""(?:bearer\s+)?(?:\[redacted\]|["'][^"'\n]*["']|[^\s,;]+)""",
        r"\1[redacted]",
        text,
    )
    return re.sub(
        r"(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA)[\w-]{8,}|\b\d{5,}:[\w-]{15,}",
        "[redacted]",
        text,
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
        self.prompt = mask(prompt, assignments="shell") if self.dm else ""
        # Each DM work turn owns a fresh WorkEvents object, even in the same chat.
        self.turn_grants = set()

    async def on_progress(self, activity: ToolActivity):
        if self.updated is not None and time.monotonic() - self.updated < 3:
            return
        self.updated = time.monotonic()
        detail = mask(activity.detail, assignments="shell")
        text = f"▶ {activity.tool} · {detail}"[:200]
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
        message = (
            f"[{self.adapter.settings.host}] {self.route.provider} · 이번 요청의 실행 권한\n"
            f"{mask(str(self.route.profile.cwd))}\n\n{self.prompt}\n\n"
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
        grants = self.turn_grants if self.dm else self.adapter.grants
        if grant in grants:
            return "allow"
        detail = mask(request.detail, assignments="shell")
        message = (
            f"[{self.adapter.settings.host}] {request.tool}\n{mask(request.cwd)}\n{detail}"
            + (f"\n\n{self.prompt}" if self.prompt else "")
        )
        if len(message.encode("utf-16-le")) > 8000:
            await self.adapter.send(self.route.key, "승인할 내용이 너무 길어 거부했어요.")
            return "deny"
        decision = await self.adapter.choose(
            self.route.key, self.user, message, approval_choices(self.dm)
        )
        if self.adapter.service.paused:
            return "deny"
        if decision == "session":
            grants.add(grant)
        return decision or "deny"
