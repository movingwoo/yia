import asyncio
import logging
import re
import subprocess
import time
from collections import OrderedDict

from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox

from yia.core.models import ProviderUnavailable, TurnInterrupted, TurnOutcome
from yia.core.ports import BackendCapabilities

from .probe import probe
from .stream import collect

log = logging.getLogger(__name__)


def clean(text):
    return re.sub(r"\ue200[^\ue201]*\ue201", "", text or "").strip()


def classify(message: str):
    text = message.lower()
    if any(
        x in text for x in ("ratelimit", "rate limit", "usage limit", "usagelimit", "quota", "429")
    ):
        raise ProviderUnavailable("rate_limit")
    if any(
        x in text
        for x in ("unauthorized", "authentication", "not logged in", "401", "login required")
    ):
        raise ProviderUnavailable("auth")
    raise RuntimeError("Codex turn failed")


class CodexBackend:
    provider_id = "codex"
    capabilities = BackendCapabilities(True, True, False, True)

    def __init__(self, base, workspace, model="", effort="low", client=None):
        self.base, self.model, self.effort = base, model or None, effort
        self.client = client or AsyncCodex(
            CodexConfig(
                cwd=str(workspace),
                config_overrides=(
                    'forced_login_method="chatgpt"',
                    'model_provider="openai"',
                    'shell_environment_policy.inherit="core"',
                    "features.hooks=false",
                    "features.apps=false",
                    "features.multi_agent=false",
                    "features.remote_plugin=false",
                    "mcp_servers={}",
                ),
            )
        )
        self.cache = OrderedDict()
        self.running = {}
        self.last = {}

    async def start(self):
        account = (await self.client.account()).account
        if not account or account.root.type != "chatgpt":
            raise ProviderUnavailable("auth")
        log.info(
            "provider=codex model=%s reasoning_effort=%s", self.model or "default", self.effort
        )

    async def close(self):
        # 0.177.4 drops its Popen reference without closing the two reader pipes.
        transport = getattr(getattr(self.client, "_client", None), "_sync", None)
        process = getattr(transport, "_proc", None)
        try:
            await self.client.close()
        finally:
            if isinstance(process, subprocess.Popen) and process.poll() is not None:
                for pipe in (process.stdout, process.stderr):
                    if pipe and not pipe.closed:
                        pipe.close()
            self.cache.clear()
            self.last.clear()

    def options(self, instructions, profile):
        write = profile.lane == "work" and profile.writable and profile.approvals
        config = {
            "web_search": profile.web_search,
            "features": {"shell_tool": write, "unified_exec": write, "shell_snapshot": False},
        }
        if write:
            config["sandbox_workspace_write"] = {
                "network_access": False,
                "exclude_tmpdir_env_var": True,
                "exclude_slash_tmp": True,
                "writable_roots": [],
            }
        return dict(
            cwd=str(profile.cwd),
            model=self.model,
            model_provider="openai",
            approval_mode=ApprovalMode.deny_all,
            sandbox=Sandbox.workspace_write if write else Sandbox.read_only,
            config=config,
            base_instructions=None if write else self.base,
            developer_instructions=instructions,
        )

    def remember(self, thread, instructions, profile):
        if not profile.ephemeral:
            self.cache[thread.id] = thread, instructions, profile
            self.cache.move_to_end(thread.id)
            if len(self.cache) > 128:
                self.last.pop(self.cache.popitem(last=False)[0], None)
        return thread

    async def create_thread(self, *, developer_instructions, profile):
        thread = await self.client.thread_start(
            **self.options(developer_instructions, profile), ephemeral=profile.ephemeral
        )
        # Ephemeral sessions cannot be resumed.
        if profile.ephemeral:
            self.cache[thread.id] = thread, developer_instructions, profile
        else:
            self.last[thread.id] = (0, 0, 0)
        return self.remember(thread, developer_instructions, profile).id

    async def thread(self, tid, instructions, profile):
        current = self.cache.get(tid)
        if current and current[1:] == (instructions, profile):
            return current[0]
        thread = await self.client.thread_resume(tid, **self.options(instructions, profile))
        return self.remember(thread, instructions, profile)

    async def run_turn(self, thread_id, prompt, *, developer_instructions, profile, events=None):
        thread = await self.thread(thread_id, developer_instructions, profile)
        try:
            handle = await thread.turn(
                prompt, effort=self.effort if profile.lane == "chat" else None
            )
            self.running[thread_id] = handle
            result = await collect(handle, events) if events else await handle.run()
        except RuntimeError as exc:
            classify(str(exc))
        except asyncio.CancelledError:
            await self.interrupt(thread_id)
            raise
        finally:
            self.running.pop(thread_id, None)
            if profile.ephemeral:
                self.cache.pop(thread_id, None)
        status = getattr(result.status, "value", result.status)
        if status == "interrupted":
            raise TurnInterrupted
        if status != "completed":
            classify(str(result.error))
        text = clean(result.final_response)
        usage = result.usage
        if not usage:
            return TurnOutcome(text)
        # The SDK reports cumulative thread counters and the last model request.
        current = tuple(
            getattr(usage.total, k)
            for k in ("input_tokens", "cached_input_tokens", "output_tokens")
        )
        prev = self.last.get(thread_id, (0, 0, 0) if profile.ephemeral else None)
        if not profile.ephemeral:
            self.last[thread_id] = current
        counts = (
            tuple(max(0, a - b) for a, b in zip(current, prev, strict=True))
            if prev
            else (usage.last.input_tokens, usage.last.cached_input_tokens, usage.last.output_tokens)
        )
        return TurnOutcome(
            text, *counts, usage.model_context_window, context_tokens=usage.last.input_tokens
        )

    async def interrupt(self, thread_id):
        if handle := self.running.get(thread_id):
            await handle.interrupt()
            return True
        return False

    async def compact(self, thread_id, *, developer_instructions, profile):
        thread = await self.thread(thread_id, developer_instructions, profile)
        started = time.monotonic()
        await thread.compact()
        async with asyncio.timeout(180):
            while True:
                await asyncio.sleep(0.4)
                state = (await thread.read()).thread.status.root.type
                if state != "active":
                    log.info("compact duration_ms=%d", (time.monotonic() - started) * 1000)
                    return state == "idle"

    async def read_only_policy(self, profile):
        opts = self.options("", profile)
        return (
            opts["sandbox"] is Sandbox.read_only
            and opts["approval_mode"] is ApprovalMode.deny_all
            and not opts["config"]["features"]["shell_tool"]
            and await probe()
        )
