import asyncio
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from conftest import message
from openai_codex import ApprovalMode, Sandbox

from yia.adapters.work import WorkEvents, mask
from yia.backends.claude import ClaudeBackend
from yia.backends.codex import CodexBackend
from yia.backends.stream import collect
from yia.core.models import ApprovalRequest, SessionKey, ToolActivity
from yia.core.router import Router
from yia.settings import Settings


@pytest.fixture
def work(app):
    a = app
    (a.tmp_path / "project").mkdir()
    (a.tmp_path / "other").mkdir()
    path = a.tmp_path / "projects.toml"
    path.write_text(
        "".join(
            f'[projects.{name}]\npath="{a.tmp_path / name}"\nprovider="codex"\n'
            for name in ("project", "other")
        )
    )
    env = {
        **a.env,
        "YIA_GROUP_ID": "-1",
        "YIA_PROJECTS_FILE": str(path),
        "YIA_GENERAL_TOPIC_ID": "1",
    }
    a.settings = Settings.load(env)
    a.router = a.ui.router = Router(a.settings, a.store)
    a.ui.settings = a.settings
    a.key = SessionKey("telegram", "-1:5")
    a.router.bind(a.key, "project")
    a.route = a.router.resolve(a.key)
    return a


async def test_topics_and_panic(work):
    a = work
    for chat, topic, text in (
        (-2, 5, "hi"),
        (-1, 6, "hello"),
        (-1, 5, "/new"),
        (-1, 5, "/bind@wrong other"),
    ):
        await a.ui.dispatch(message(text, 100, chat, topic))
    assert not a.fake.history and not a.bot.send_message.called
    await a.ui.dispatch(message("hi", 100, -1, 5))
    old = a.store.get(a.route)
    assert old.lane == "work"
    await a.ui.dispatch(message("/bind@yia_bot other", 100, -1, 5))
    assert a.store.get(a.route) is None
    await a.ui.dispatch(message("/undo@yia_bot", 100, -1, 5))
    assert not a.store.get(a.route)
    await a.ui.dispatch(message("hi", 100, -1, 5))
    assert a.store.get(a.route).cwd.endswith("other")
    await a.ui.dispatch(message("hi", 100, -1, None))
    assert a.fake.history[-1][2]["profile"].lane == "chat"
    task = asyncio.create_task(a.ui.dispatch(message("wait", 100, -1, 5)))
    await asyncio.wait_for(a.fake.started.wait(), 1)
    await a.ui.dispatch(message("/panic"))
    await asyncio.wait_for(task, 1)
    await a.ui.dispatch(message("blocked", 100, -1, 5))
    assert not any(h[1] == "blocked" for h in a.fake.history)
    await a.ui.dispatch(message("/unbind@yia_bot", 100, -1, 5))
    assert not a.router.owns(a.key)


async def test_scoped_approvals(work):
    a = work
    events = WorkEvents(a.ui, a.route, 100)
    req = ApprovalRequest("Bash", "pytest", "project")
    task = asyncio.create_task(events.request_approval(req))
    await asyncio.sleep(0.01)
    token = next(iter(a.ui.buttons.pending))
    event = message("test", 100, -1, 6)
    event.callback_query = NS(data=token + ":session", message=event.message, answer=AsyncMock())
    await a.ui.dispatch(event)
    assert not task.done()
    event.message.message_thread_id = 5
    await a.ui.dispatch(event)
    assert await asyncio.wait_for(task, 1) == "session"
    assert await events.request_approval(req) == "allow"
    a.ui.settings = replace(a.settings, timeout=0.01)
    assert await events.request_approval(replace(req, detail="other")) == "deny"
    await a.ui.dispatch(message("/new@yia_bot", 100, -1, 5))
    assert await events.request_approval(req) == "deny"
    assert not a.ui.buttons.pending


async def test_sdk_approval_edit_test_and_escape(work):
    profile = work.route.profile
    root = profile.cwd
    events = NS(on_progress=AsyncMock(), request_approval=AsyncMock(return_value="allow"))
    backend = ClaudeBackend("base")
    opts = backend.options("pending-1", "facts", profile, events)
    assert opts.permission_mode == "default" and opts.system_prompt["preset"] == "claude_code"
    assert opts.sandbox["failIfUnavailable"] and not opts.sandbox["allowUnsandboxedCommands"]
    permit = opts.can_use_tool
    (root / "link").symlink_to(root.parent)
    for path in (
        "../outside",
        str(root.parent / "secret"),
        "link/file",
        ".env",
        ".git/hooks/pre-commit",
    ):
        assert (await permit("Write", {"file_path": path}, None)).behavior == "deny"
    assert (await permit("Read", {"file_path": "a"}, None)).behavior == "allow"
    assert (
        await permit("Bash", {"command": "ls", "dangerouslyDisableSandbox": True}, None)
    ).behavior == "deny"
    assert events.request_approval.await_count == 0
    guard = opts.hooks["PreToolUse"][0].hooks[0]
    hook = await guard({"tool_name": "Write", "tool_input": {"file_path": "verify.py"}}, None, None)
    assert hook["hookSpecificOutput"]["permissionDecision"] == "allow"
    (root / "verify.py").write_text("assert 1+1 == 2\n")
    assert (await permit("Bash", {"command": "python verify.py"}, None)).behavior == "allow"
    import sys

    result = await asyncio.create_subprocess_exec(sys.executable, "verify.py", cwd=root)
    assert await result.wait() == 0
    events.request_approval.return_value = "deny"
    assert (await permit("Edit", {"file_path": "verify.py"}, None)).behavior == "deny"
    assert events.request_approval.await_count == 3
    assert not (root.parent / "outside").exists()


async def test_codex_turn_gate_and_progress(work):
    a = work
    opts = CodexBackend("", a.tmp_path, client=AsyncMock()).options("i", a.route.profile)
    assert (
        opts["sandbox"] is Sandbox.workspace_write
        and opts["approval_mode"] is ApprovalMode.deny_all
    )
    assert not opts["config"]["sandbox_workspace_write"]["network_access"]
    a.fake.capabilities = replace(a.fake.capabilities, approvals=False)
    events = NS(request_approval=AsyncMock(return_value="deny"))
    from yia.core.models import Refused

    with pytest.raises(Refused):
        await a.service.turn(a.route, "go", events)
    assert not a.fake.history
    events.request_approval.return_value = "allow"
    await a.service.turn(a.route, "go", events)
    assert a.fake.history
    events = WorkEvents(a.ui, a.route, 100)
    await events.on_progress(ToolActivity("Bash", "token=SHOULDHIDE"))
    await events.on_progress(ToolActivity("Write", "one"))
    assert a.bot.send_message.await_count == 1
    assert "SHOULDHIDE" not in a.bot.send_message.await_args.kwargs["text"]
    await a.ui.deliver(a.key, "final", events)
    events.message.edit_text.assert_awaited_once_with("final")
    assert "abcd" not in mask("API_KEY=abcd\nBearer abcd\nAWS_SECRET=abcd")

    async def stream():
        for method, item in (
            ("item/started", NS(type="commandExecution", command="pytest")),
            ("item/completed", NS(type="agentMessage", phase="final_answer", text="done")),
        ):
            yield NS(method=method, payload=NS(item=NS(root=item)))
        yield NS(
            method="turn/completed", payload=NS(turn=NS(id="a", status="completed", error=None))
        )

    assert (await collect(NS(stream=stream, id="a"), events)).final_response == "done"
