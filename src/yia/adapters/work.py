import hashlib
import re
import time
from contextlib import suppress

from telegram.error import TelegramError

from yia.core.models import ApprovalRequest, ToolActivity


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
            route.profile.dm and route.profile.lane == "work" and route.key.external_id == str(user)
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
