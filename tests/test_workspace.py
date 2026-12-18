"""DM browsing, provider handoff and approvals, all on disposable local files."""

import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import claude_agent_sdk as sdk
import pytest
from conftest import message
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai_codex import ApprovalMode, Sandbox

from yia.adapters.work import WorkEvents
from yia.backends.claude import ClaudeBackend
from yia.backends.codex import CodexBackend
from yia.core.models import ApprovalRequest, Refused, SessionKey, WorkRequest
from yia.core.router import Router
from yia.settings import Settings
from yia.workspace import MAX_BYTES, SERVER, TOOLS, Workspace, server_config


@pytest.fixture
def repo(app):
    project = app.settings.workspace_dir / "notes app"
    project.mkdir(parents=True)
    (project / "app.py").write_text("a = 41\nanswer = a + 1\n")
    return project


async def test_real_local_workspace_tools(app, repo):
    params = StdioServerParameters(**server_config(repo.parent))
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert {tool.name for tool in (await client.list_tools()).tools} == set(TOOLS)
        for tool, args, expected in [
            ("list_directory", {}, "notes app/"),
            ("search_source", {"query": "answer"}, "notes app/app.py:2: answer"),
            ("read_source", {"path": "notes app/app.py", "start": 2}, "2: answer = a + 1"),
            ("request_work", {"folder": "notes app", "task": "add tests"}, "Proposed"),
        ]:
            response = await client.call_tool(tool, args)
            assert not response.is_error and expected in response.content[0].text
    assert list(repo.iterdir()) == [repo / "app.py"]


def test_browse_excludes_secrets_links_and_outside(app, repo):
    outside = app.tmp_path / "outside.py"
    outside.write_text("canary")
    for name in (".env", ".env.local", "server.key", "credentials.json", "app.log"):
        (repo / name).write_text("canary")
    (repo / "linked").symlink_to(outside)
    (repo / "escape").symlink_to(app.tmp_path)
    (repo / "hardlink").hardlink_to(outside)
    (repo / "binary").write_bytes(b"\0canary")
    (repo / "large").write_bytes(b"x" * (MAX_BYTES + 1))
    workspace = Workspace(repo, Path.cwd())
    assert workspace.list_directory().splitlines() == ["app.py", "binary", "large"]
    assert "canary" not in workspace.search_source("canary")
    for name in (
        "../outside.py",
        str(outside),
        ".env",
        "server.key",
        "linked",
        "escape/outside.py",
        "hardlink",
        "large",
        "binary",
    ):
        with pytest.raises((Refused, ValueError)):
            workspace.read_source(name)
    for name in ("escape", "..", str(app.tmp_path), "app.py"):
        with pytest.raises(Refused):
            workspace.project(name)


def test_workspace_may_contain_bot_but_cannot_edit_it_or_read_bot_state(app):
    bot = Path.cwd()
    workspace = Workspace(bot.parent, bot)
    (bot / "src").mkdir()
    (bot / "src/main.py").write_text("print(1)")
    assert "print(1)" in workspace.read_source(bot / "src/main.py")
    alias = bot.with_name(bot.name.swapcase())
    for name in (bot / "data", bot / "config", bot / ".env", alias / "DATA", bot / "CONFIG"):
        with pytest.raises(Refused):
            workspace.path(name)
    for folder in (".", bot, bot / "src", alias, alias / "SRC"):
        with pytest.raises(Refused):
            workspace.project(folder)


def test_yolo_default_and_validation(app):
    assert not app.settings.yolo
    assert Settings.load({**app.env, "YIA_YOLO": "true"}).yolo
    for value in ("yes", "falsee", "0", ""):
        with pytest.raises(ValueError, match="YIA_YOLO"):
            Settings.load({**app.env, "YIA_YOLO": value})
    for path in ("/", "~"):
        with pytest.raises(ValueError):
            Settings.load({**app.env, "YIA_WORKSPACE_DIR": path})


async def test_dm_read_propose_approve_and_return_to_same_chat(app, repo):
    app.fake.capabilities = replace(app.fake.capabilities, approvals=False)
    original = app.fake.run_turn

    async def turn(tid, prompt, **kwargs):
        result = await original(tid, prompt, **kwargs)
        if prompt == "고쳐줘":
            return replace(result, work=WorkRequest(repo.name, "app.py 수정 후 테스트"))
        return result

    app.fake.run_turn = turn
    app.ui.choose = AsyncMock(return_value="scoped")
    await app.ui.dispatch(message("소스 확인"))
    app.ui.choose.assert_not_awaited()
    first = app.store.get(app.route)
    await app.ui.dispatch(message("고쳐줘"))
    approval = app.ui.choose.await_args.args[2]
    assert str(repo) in approval and "app.py 수정 후 테스트" in approval
    tid, text, kwargs = app.fake.history[-1]
    profile = kwargs["profile"]
    assert profile.lane == "work" and profile.cwd == repo
    assert profile.ephemeral and profile.writable and not profile.browse and not profile.cli
    assert "고쳐줘" in text and "app.py 수정 후 테스트" in text
    assert tid != first.thread_id and app.store.get(app.route).thread_id == first.thread_id
    await app.ui.dispatch(message("다시 확인"))
    assert app.fake.history[-1][0] == first.thread_id
    assert app.fake.history[-1][2]["profile"].browse
    assert "app.py 수정 후 테스트" not in str(list(app.store.db.iterdump()))


async def test_dm_explicit_work_guard_and_yolo(app, repo):
    app.fake.capabilities = replace(app.fake.capabilities, approvals=False)
    cmd = '/work "notes app" 테스트 추가'
    app.ui.choose = AsyncMock(return_value="deny")
    await app.ui.dispatch(message(cmd))
    app.ui.choose.assert_awaited_once()
    assert not app.fake.history
    await app.ui.dispatch(message("/status"))
    status = app.bot.send_message.await_args.kwargs["text"]
    assert "모델 test-model" in status and "승인 요청" in status and str(repo.parent) in status
    app.ui.settings = replace(app.settings, yolo=True)
    await app.ui.dispatch(message("/status"))
    assert "추가 승인 생략 (YOLO)" in app.bot.send_message.await_args.kwargs["text"]
    app.ui.choose = AsyncMock(return_value="cli")
    await app.ui.dispatch(message(cmd))
    assert app.fake.history[-1][1] == "테스트 추가"
    assert app.fake.history[-1][2]["profile"].cwd == repo
    assert app.fake.history[-1][2]["profile"].cli
    assert not app.store.get(app.route)
    for text in ("/work", "/work ../outside x", "/work missing x", "/panic", cmd):
        await app.ui.dispatch(message(text))
    app.ui.choose.assert_awaited_once()
    assert len(app.fake.history) == 1


@pytest.mark.parametrize(
    "command,preview",
    [
        ("PYTHONPATH=src pytest -q", "PYTHONPATH=[redacted] pytest -q"),
        ("sh -c 'PYTHONPATH=src pytest -q'", "sh -c 'PYTHONPATH=[redacted] pytest -q'"),
        ('bash -lc "A=one; B=two run"', 'bash -lc "A=[redacted]; B=[redacted] run"'),
        ("TOKEN=example&&pytest -q", "TOKEN=[redacted]&&pytest -q"),
        ("TOKEN= pytest -q", "TOKEN=[redacted] pytest -q"),
        ("export DEMO=value>notes; run", "export DEMO=[redacted]>notes; run"),
        (
            """env "DEMO=two words" 'OTHER=private' pytest -q""",
            "env DEMO=[redacted] OTHER=[redacted] pytest -q",
        ),
        (
            r"""env A='one two' B="x y" C=a\ b run""",
            "env A=[redacted] B=[redacted] C=[redacted] run",
        ),
        (
            "export A=one; B=two run && C=three check",
            "export A=[redacted]; B=[redacted] run && C=[redacted] check",
        ),
    ],
)
async def test_dm_command_preview_hides_only_assignment_values(app, repo, command, preview):
    route = replace(app.router.workspace_work(app.route, repo.name), provider="claude")
    events = WorkEvents(app.ui, route, 100, command)
    app.ui.choose = AsyncMock(side_effect=["scoped", "deny"])
    assert await events.choose_work_mode() == "scoped"
    mode = app.ui.choose.await_args.args[2]
    assert preview in mode and command not in mode and "일반 CLI" in mode
    opts = ClaudeBackend("base").options("pending-1", "work", route.profile, events)
    result = await opts.can_use_tool("Bash", {"command": command}, None)
    assert result.behavior == "deny"
    assert app.bot.send_message.await_args.kwargs["text"] == f"▶ Bash · {preview}"
    approval = app.ui.choose.await_args.args[2]
    assert approval.count(preview) == 2 and command not in approval


async def test_stop_and_changed_path_fail_closed(app, repo):
    app.fake.capabilities = replace(app.fake.capabilities, approvals=False)
    cmd = '/work "notes app" edit'
    started = asyncio.Event()

    async def wait(*args):
        started.set()
        await asyncio.Event().wait()

    app.ui.choose = wait
    task = asyncio.create_task(app.ui.dispatch(message(cmd)))
    await asyncio.wait_for(started.wait(), 1)
    await app.ui.dispatch(message("/stop"))
    await asyncio.wait_for(task, 1)

    async def swap(*args):
        repo.rename(repo.with_name("replaced"))
        repo.symlink_to(app.tmp_path)
        return "cli"

    app.ui.choose = swap
    await app.ui.dispatch(message(cmd))
    assert "경로가 변경" in app.bot.send_message.await_args.kwargs["text"]
    assert not app.fake.history


@pytest.mark.parametrize("approvals", [True, False])
async def test_cli_choice_is_a_fresh_dm_decision_per_request(app, repo, approvals):
    app.fake.capabilities = replace(app.fake.capabilities, approvals=approvals)
    app.ui.settings = replace(app.settings, yolo=True)
    app.ui.choose = AsyncMock(side_effect=["cli", "scoped", None, "session", "allow"])
    for _ in range(5):
        await app.ui.dispatch(message('/work "notes app" 검증 후 PR 올려줘'))
    assert app.ui.choose.await_count == 5
    _, user, notice, choices = app.ui.choose.await_args.args
    assert user == 100 and set(choices) == {"cli", "scoped", "deny"}
    assert all(word in notice for word in ("PR 올려줘", "인증 정보", "일반 CLI", str(repo)))
    first, second = app.fake.history
    assert first[2]["profile"].cli and not second[2]["profile"].cli
    assert "GitHub CLI" in first[2]["developer_instructions"]
    assert "GitHub CLI" not in second[2]["developer_instructions"]
    assert first[0] != second[0] and not app.store.get(app.route) and not app.ui.grants
    work = app.router.workspace_work(app.route, repo.name)
    events = WorkEvents(app.ui, work, 101)
    with pytest.raises(Refused):
        await app.service.turn(work, "other user", events)
    with pytest.raises(Refused):
        await app.service.turn(replace(work, profile=first[2]["profile"]), "reuse", events)
    assert app.ui.choose.await_count == 5


async def test_cli_routing_to_both_sdks_is_ephemeral_and_explicit(app, repo):
    work = app.router.workspace_work(app.route, repo.name)
    cli = replace(work.profile, cli=True)
    for change in ({"dm": False}, {"ephemeral": False}, {"lane": "scheduled"}, {"lane": "chat"}):
        with pytest.raises(ValueError):
            replace(cli, **change)
    codex = CodexBackend("base", repo, client=AsyncMock())
    options = codex.options("work", cli)
    assert options["sandbox"] is Sandbox.full_access
    assert options["config"]["features"]["shell_tool"]
    assert "permissions" not in options["config"]
    assert codex.options("work", work.profile)["sandbox"] is None
    events = WorkEvents(app.ui, work, 100)
    app.ui.choose = AsyncMock(return_value="deny")
    claude = ClaudeBackend("base").options("pending-1", "work", cli, events)
    assert claude.permission_mode == "bypassPermissions" and not claude.sandbox["enabled"]
    assert claude.extra_args == {"no-session-persistence": None}
    assert claude.can_use_tool is None
    guard = claude.hooks["PreToolUse"][0].hooks[0]
    decision = await guard(
        {"tool_name": "Bash", "tool_input": {"command": "gh pr create"}}, None, None
    )
    assert decision["hookSpecificOutput"]["permissionDecision"] == "allow"
    app.ui.choose.assert_not_awaited()


async def test_provider_access_is_dm_only(app, repo):
    cfg = replace(app.settings, group=-123, general=1, yolo=True)
    router = Router(cfg, app.store)
    general = router.resolve(SessionKey("telegram", "-123:1"))
    with pytest.raises(Refused):
        router.workspace_work(general, repo.name)
    codex = CodexBackend("base", app.tmp_path, client=AsyncMock())
    claude = ClaudeBackend("base")
    dm = app.route.profile
    for profile in (general.profile, replace(dm, lane="scheduled", ephemeral=True)):
        assert "mcp_servers" not in codex.options("test", profile)["config"]
        assert not claude.options("pending-1", "test", profile).mcp_servers
    opts = codex.options("test", dm)
    assert opts["sandbox"] is Sandbox.read_only
    assert opts["approval_mode"] is ApprovalMode.deny_all
    assert set(opts["config"]["mcp_servers"]) == {SERVER}
    assert not opts["config"]["features"]["shell_tool"]
    assert "request_work" in opts["base_instructions"]
    c = claude.options("pending-1", "test", dm)
    assert set(c.mcp_servers) == {SERVER} and "Bash" in c.disallowed_tools
    assert f"mcp__{SERVER}__read_source" in c.allowed_tools
    work = router.workspace_work(app.route, repo.name)
    opts = codex.options("test", work.profile)
    assert opts["sandbox"] is None and opts["approval_mode"] is ApprovalMode.deny_all
    assert "mcp_servers" not in opts["config"]
    permissions = opts["config"]["permissions"][opts["config"]["default_permissions"]]
    assert permissions["filesystem"][str(repo)] == "write"
    assert not permissions["network"]["enabled"]
    app.ui.settings = cfg
    app.ui.choose = AsyncMock(return_value="deny")
    events = WorkEvents(app.ui, work, 100)
    c = claude.options("pending-1", "test", work.profile, events)
    assert (await c.can_use_tool("Edit", {"file_path": "app.py"}, None)).behavior == "allow"
    assert (await c.can_use_tool("Edit", {"file_path": "../x"}, None)).behavior == "deny"
    assert (await c.can_use_tool("Bash", {"command": "pytest"}, None)).behavior == "allow"
    app.ui.choose.assert_not_awaited()
    group = replace(general, profile=replace(work.profile, dm=False))
    req = ApprovalRequest("Bash", "pytest", str(repo))
    assert await WorkEvents(app.ui, group, 100).request_approval(req) == "deny"
    app.ui.choose.assert_awaited_once()


@pytest.mark.parametrize("success", [True, False])
async def test_only_successful_mcp_calls_request_work(app, repo, success):
    args = {"folder": repo.name, "task": "fix"}
    expected = WorkRequest(**args) if success else None
    client = AsyncMock()
    client.thread_start.return_value.id = "session"
    backend = CodexBackend("base", repo, client=client)
    options = dict(developer_instructions="test", profile=app.route.profile)
    tid = await backend.create_thread(**options)
    item = NS(
        type="mcpToolCall",
        server=SERVER,
        tool="request_work",
        arguments=args,
        status=NS(value="completed" if success else "failed"),
        result=NS(),
    )
    client.thread_start.return_value.turn.return_value.run.return_value = NS(
        status="completed",
        final_response="request_work",
        items=[NS(root=item)],
        usage=None,
    )
    outcome = await backend.run_turn(tid, "fix", **options)
    assert outcome.work == expected

    async def messages():
        yield sdk.AssistantMessage(
            [sdk.ToolUseBlock("id", f"mcp__{SERVER}__request_work", args)], "test-claude"
        )
        yield sdk.UserMessage([sdk.ToolResultBlock("id", is_error=not success)])
        yield sdk.ResultMessage("success", 1, 1, False, 1, "session", result="request_work")

    factory = MagicMock()
    factory.return_value.__aenter__.return_value = NS(
        query=AsyncMock(), receive_response=messages, get_context_usage=AsyncMock(return_value={})
    )
    claude = ClaudeBackend("base", client_factory=factory)
    outcome = await claude.run_turn("pending-1", "fix", **options)
    assert outcome.work == expected and outcome.model == "test-claude"
