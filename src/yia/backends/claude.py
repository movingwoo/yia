import asyncio
import json
from pathlib import Path
from uuid import uuid4

import claude_agent_sdk as sdk

from yia import workspace
from yia.core.models import ModelInfo, ProviderUnavailable, TurnInterrupted, TurnOutcome
from yia.core.ports import BackendCapabilities

from .permissions import claude_work

CLI = Path(sdk.__file__).parent / "_bundled" / "claude"
BLOCKED = [
    "Read",
    "Write",
    "Edit",
    "Bash",
    "Glob",
    "Grep",
    "NotebookEdit",
    "Agent",
    "Task",
    "Skill",
    "PowerShell",
]


class ClaudeBackend:
    provider_id = "claude"
    capabilities = BackendCapabilities(False, True, True, True)

    def __init__(
        self, base, model="", client_factory=sdk.ClaudeSDKClient, approval_timeout=600, effort=None
    ):
        self.approval_timeout = approval_timeout
        self.base = base
        self.model = model or None
        self.cli_default = None
        self.effort = effort
        self.client_factory = client_factory
        self.active = {}
        self.stopped = set()

    async def start(self):
        # Check the CLI's own account summary. Never read the credential store.
        proc = await asyncio.create_subprocess_exec(
            str(CLI),
            "auth",
            "status",
            "--json",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 15)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        try:
            status = json.loads(stdout)
        except ValueError:
            raise ProviderUnavailable("auth") from None
        if (
            proc.returncode
            or not status.get("loggedIn")
            or status.get("authMethod") not in {"claude.ai", "oauth", "oauth_token"}
            or status.get("apiProvider", "firstParty") != "firstParty"
        ):
            raise ProviderUnavailable("auth")

    async def close(self):
        await asyncio.gather(
            *(self.interrupt(tid) for tid in list(self.active)), return_exceptions=True
        )

    async def create_thread(self, *, developer_instructions, profile):
        return "pending-" + str(uuid4())

    async def list_models(self):
        options = sdk.ClaudeAgentOptions(
            cli_path=CLI,
            setting_sources=[],
            strict_mcp_config=True,
            tools=[],
            permission_mode="dontAsk",
            env={"DISABLE_AUTOUPDATER": "1"},
            extra_args={"no-session-persistence": None},
        )
        async with self.client_factory(options=options) as client:
            info = await client.get_server_info()
        entries = (info or {}).get("models", [])
        self.cli_default = next(
            (item.get("resolvedModel") for item in entries if item["value"] == "default"), None
        )
        models = {}
        for item in entries:
            value = item["value"]
            name = item.get("resolvedModel") or value
            if name == "default" or (value == "default" and name in models):
                continue
            alias = None if value in ("default", name) else value
            models[name] = ModelInfo(
                name,
                tuple(item.get("supportedEffortLevels") or ())
                if item.get("supportsEffort", True)
                else (),
                alias=alias,
                is_default=name == self.cli_default,
            )
        return list(models.values())

    def options(self, thread_id, instructions, profile, events=None):
        fresh = thread_id.startswith("pending-")
        common = dict(
            cli_path=CLI,
            model=profile.model or self.model,
            effort=profile.reasoning_effort(self.effort),
            setting_sources=[],
            strict_mcp_config=True,
            cwd=profile.cwd,
            env={"DISABLE_AUTOUPDATER": "1"},
            resume=None if fresh else thread_id,
            extra_args={"no-session-persistence": None} if profile.ephemeral else {},
        )
        if profile.lane == "work":
            return sdk.ClaudeAgentOptions(
                **common,
                **claude_work(profile, events, self.approval_timeout),
                system_prompt={"type": "preset", "preset": "claude_code", "append": instructions},
            )
        web = ["WebSearch", "WebFetch"] if profile.web_search != "disabled" else []
        browse = profile.browse
        if browse:
            instructions = workspace.INSTRUCTIONS + "\n" + instructions
        local = [f"mcp__{workspace.SERVER}__{name}" for name in workspace.TOOLS] if browse else []
        return sdk.ClaudeAgentOptions(
            **common,
            tools=web,
            mcp_servers={workspace.SERVER: workspace.server_config(profile.cwd)} if browse else {},
            allowed_tools=web + local,
            disallowed_tools=BLOCKED,
            system_prompt=self.base + "\n" + instructions,
            permission_mode="dontAsk",
        )

    async def thread_model(self, thread_id):
        return self.model or self.cli_default

    async def run_turn(self, thread_id, prompt, *, developer_instructions, profile, events=None):
        options = self.options(thread_id, developer_instructions, profile, events)
        async with self.client_factory(options=options) as client:
            self.active[thread_id] = client
            try:
                await client.query(prompt)
                pending = {}
                work = model = None
                async for msg in client.receive_response():
                    if isinstance(msg, sdk.AssistantMessage) and not msg.parent_tool_use_id:
                        model = msg.model
                        if profile.browse:
                            for block in msg.content:
                                if isinstance(block, sdk.ToolUseBlock) and (
                                    block.name == f"mcp__{workspace.SERVER}__request_work"
                                ):
                                    pending[block.id] = block.input
                    if (
                        pending
                        and isinstance(msg, sdk.UserMessage)
                        and isinstance(msg.content, list)
                    ):
                        for block in msg.content:
                            if isinstance(block, sdk.ToolResultBlock):
                                args = pending.pop(block.tool_use_id, None)
                                if args and not block.is_error:
                                    work = workspace.proposal(args)
                    if not isinstance(msg, sdk.ResultMessage):
                        continue
                    if thread_id in self.stopped or msg.subtype in ("interrupted", "cancelled"):
                        raise TurnInterrupted
                    if msg.is_error:
                        reason = str(msg.errors or msg.result or "").lower()
                        if (
                            msg.api_error_status in (401, 403)
                            or "login" in reason
                            or "not logged" in reason
                        ):
                            raise ProviderUnavailable("auth")
                        if msg.api_error_status == 429 or "limit" in reason:
                            raise ProviderUnavailable("rate_limit")
                        raise RuntimeError("Claude turn failed")
                    try:
                        context = await asyncio.wait_for(client.get_context_usage(), 5)
                    except Exception:
                        context = {}
                    usage = msg.usage or {}
                    # Claude reports uncached input separately from both kinds of cache tokens.
                    total = (
                        sum(
                            usage.get(k) or 0
                            for k in (
                                "input_tokens",
                                "cache_read_input_tokens",
                                "cache_creation_input_tokens",
                            )
                        )
                        if "input_tokens" in usage
                        else None
                    )
                    return TurnOutcome(
                        msg.result or "",
                        total,
                        usage.get("cache_read_input_tokens"),
                        usage.get("output_tokens"),
                        context.get("maxTokens"),
                        msg.session_id,
                        context.get("totalTokens"),
                        work=work,
                        model=model or next(iter(msg.model_usage or {}), None),
                    )
                raise RuntimeError("Missing ResultMessage")
            except Exception as exc:
                if thread_id in self.stopped:
                    raise TurnInterrupted from exc
                raise
            finally:
                self.active.pop(thread_id, None)
                self.stopped.discard(thread_id)

    async def interrupt(self, thread_id):
        if client := self.active.get(thread_id):
            self.stopped.add(thread_id)
            await client.interrupt()
            return True
        return False

    async def compact(self, thread_id, *, developer_instructions, profile):
        return False

    async def read_only_policy(self, profile):
        opts = self.options("pending-check", "", profile)
        return (
            opts.permission_mode == "dontAsk"
            and set(BLOCKED) <= set(opts.disallowed_tools)
            and not opts.tools
        )
