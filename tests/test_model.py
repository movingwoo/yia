"""Model selection uses SDK metadata only. No login, generated text or Telegram traffic."""

from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import claude_agent_sdk as sdk
import pytest
from conftest import Fake, message

from yia.backends.claude import ClaudeBackend
from yia.backends.codex import CodexBackend
from yia.backends.factory import BackendRegistry, build_registry
from yia.core.models import ProviderUnavailable, SessionKey
from yia.core.router import Router
from yia.core.service import ConversationService
from yia.settings import Provider, Settings
from yia.storage.sqlite import SQLite


async def ask(app, text, user=100):
    await app.ui.dispatch(message(text, user, user))
    return app.bot.send_message.await_args.kwargs["text"]


def enable_claude(app, claude):
    cfg = replace(app.settings, providers={**app.settings.providers, "claude": Provider()})
    app.ui.router = Router(cfg, app.store)
    app.ui.settings = cfg
    app.service.registry = BackendRegistry(
        {"codex": app.fake, "claude": claude}, {"codex": 2, "claude": 1}
    )


async def test_choice_persists_per_conversation_and_provider_including_retry_and_work(app):
    claude = Fake("claude")
    enable_claude(app, claude)
    await ask(app, "first")
    first = app.fake.history[-1][0]
    menu = await ask(app, "/model")
    assert "모델 test-model" in menu and "test-codex · medium, high" in menu
    assert "추론 강도 high" in await ask(app, "/model test-codex high")
    for cmd in ("/model other", "/model test-codex low", "/model default high", "/model a b c"):
        assert "적용" not in await ask(app, cmd)
    assert "추론 강도 high" in await ask(app, "/status")
    assert "test-codex" not in await ask(app, "/status", 101)
    assert len(app.fake.history) == 1
    await ask(app, "/use claude")
    assert "test-codex" not in await ask(app, "/status")
    assert "claude-sonnet" in await ask(app, "/model sonnet high")
    (app.settings.workspace_dir / "notes").mkdir(parents=True)
    app.ui.choose = AsyncMock(return_value="scoped")
    await ask(app, "/work notes edit")
    work = claude.history[-1][2]["profile"]
    assert work.ephemeral and (work.model, work.effort) == ("claude-sonnet", "high")
    await ask(app, "/use codex")
    app.fake.failure = ProviderUnavailable("rate_limit")
    app.ui.choose = AsyncMock(return_value="claude")
    await ask(app, "retry")
    assert app.fake.history[-1][0] == first
    assert claude.history[-1][2]["profile"].model == "claude-sonnet"
    assert app.fake.history[-1][2]["profile"].model == "test-codex"
    app.fake.failure = None
    await ask(app, "/new")
    store = SQLite(app.tmp_path / "data/yia.db")
    try:
        restarted = ConversationService(store, app.service.registry, "owner", "persona")
        await restarted.turn(app.route, "again")
        profile = app.fake.history[-1][2]["profile"]
        assert (profile.model, profile.effort) == ("test-codex", "high")
        scheduled = replace(app.route, key=SessionKey("job", "100"))
        await restarted.turn(scheduled, "scheduled")
        assert app.fake.history[-1][2]["profile"].model is None
    finally:
        store.close()
    app.fake.list_models = AsyncMock(side_effect=RuntimeError("private error"))
    error = await ask(app, "/model")
    assert "가져오지 못" in error and "test-codex" in error and "private error" not in error
    assert "복구" in await ask(app, "/model default")
    app.fake.list_models.assert_awaited_once()
    await ask(app, "reset")
    assert app.fake.history[-1][2]["profile"].model is None
    await ask(app, "/use claude")
    assert "claude-sonnet" in await ask(app, "/status")


async def test_model_menu_is_one_shot_nonblocking_and_bound_to_owner_and_topic(app):
    cfg = replace(app.settings, group=-123, general=1)
    app.ui.settings = cfg
    app.ui.router = Router(cfg, app.store)
    await app.ui.dispatch(message("/model@yia_bot", chat=-123, topic=1))
    rows = app.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
    assert [row[0].text for row in rows] == ["test-codex", "기본값 복구"]
    assert not app.ui.hosts.busy and not app.ui.buttons.pending
    token = rows[0][0].callback_data

    async def tap(user=100, topic=1, data=token):
        event = message("button", user=user, chat=-123, topic=topic)
        event.message.reply_markup = NS(inline_keyboard=rows)
        event.callback_query = NS(
            message=event.message,
            data=data,
            answer=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        await app.ui.dispatch(event)
        return event.callback_query.answer

    for wrong in (await tap(101), await tap(topic=2), await tap(data="model:allow")):
        assert "만료" in wrong.await_args.args[0]
    await tap()
    assert "추론 강도 medium" in app.bot.send_message.await_args.kwargs["text"]
    assert "만료" in (await tap()).await_args.args[0]
    assert not app.fake.history
    assert "test-codex" not in await ask(app, "/status")
    await app.ui.dispatch(message("next", chat=-123, topic=1))
    assert app.fake.history[-1][2]["profile"].model == "test-codex"


async def test_codex_uses_catalog_on_existing_thread_and_restores_config(app):
    client = AsyncMock()
    item = NS(
        model="codex-large",
        hidden=False,
        is_default=True,
        default_reasoning_effort=NS(value="medium"),
        supported_reasoning_efforts=[NS(reasoning_effort=NS(value="high"))],
    )
    client.models.return_value = NS(data=[item, NS(hidden=True)])
    thread = client.thread_start.return_value
    thread.id = "one"
    client.thread_resume.return_value = thread
    thread.turn.return_value.run.return_value = NS(
        status="completed", final_response="ok", usage=None
    )
    backend = CodexBackend("base", app.tmp_path, model="configured", client=client)
    backend.start = AsyncMock()
    app.service.registry = BackendRegistry({"codex": backend}, {"codex": 1})
    assert "codex-large" in await ask(app, "/model")
    client.thread_start.assert_not_awaited()
    await ask(app, "before")
    await ask(app, "/model codex-large high")
    await ask(app, "after")
    thread.turn.assert_awaited_with("after", effort="high", model="codex-large")
    assert client.thread_resume.await_args.kwargs["model"] == "codex-large"
    await ask(app, "/model default")
    await ask(app, "back")
    thread.turn.assert_awaited_with("back", effort="low", model="configured")
    client.thread_start.assert_awaited_once()


@pytest.mark.parametrize("yolo", [False, True])
async def test_claude_catalog_and_yolo_apply_together_on_dm_work(app, yolo):
    factory = MagicMock()
    client = factory.return_value.__aenter__.return_value
    client.get_server_info = AsyncMock(
        return_value={
            "models": [
                {"value": "default", "resolvedModel": "claude-sonnet"},
                {
                    "value": "sonnet",
                    "resolvedModel": "claude-sonnet",
                    "supportsEffort": True,
                    "supportedEffortLevels": ["low", "high"],
                },
                {"value": "haiku", "supportsEffort": False},
            ]
        }
    )
    client.query = AsyncMock()
    client.get_context_usage = AsyncMock(return_value={})

    async def messages():
        yield sdk.ResultMessage("success", 1, 1, False, 1, "session", result="ok")

    client.receive_response = messages
    backend = ClaudeBackend("base", client_factory=factory)
    backend.start = AsyncMock()
    enable_claude(app, backend)
    app.ui.settings = replace(app.ui.settings, yolo=yolo)
    app.ui.choose = AsyncMock(side_effect=["scoped", "deny", "deny"])
    (app.settings.workspace_dir / "notes").mkdir(parents=True)
    await ask(app, "/use claude")
    listing = await ask(app, "/model")
    assert "모델 claude-sonnet" in listing and "claude-sonnet (sonnet) · low, high" in listing
    assert "직접 지정 불가" in await ask(app, "/model haiku high")
    assert "low, high" in await ask(app, "/model sonnet xhigh")
    assert "적용" in await ask(app, "/model claude-sonnet")
    assert "적용" in await ask(app, "/model sonnet high")
    client.query.assert_not_awaited()
    status = await ask(app, "/status")
    assert (
        "추가 승인 생략 (YOLO)" if yolo else "승인 요청"
    ) in status and "추론 강도 high" in status
    await ask(app, "read")
    chat = factory.call_args.kwargs["options"]
    assert (
        chat.model == "claude-sonnet" and chat.effort == "high" and "Bash" in chat.disallowed_tools
    )
    await ask(app, "/work notes edit")
    opts = factory.call_args.kwargs["options"]
    assert (opts.model, opts.effort) == ("claude-sonnet", "high")
    assert opts.sandbox["enabled"] and not opts.sandbox["allowUnsandboxedCommands"]
    guard = opts.hooks["PreToolUse"][0].hooks[0]
    for tool, data in (("Edit", {"file_path": "app.py"}), ("Bash", {"command": "pytest"})):
        result = await guard({"tool_name": tool, "tool_input": data}, "id", None)
        assert result["hookSpecificOutput"]["permissionDecision"] == ("allow" if yolo else "deny")
    assert app.ui.choose.await_count == (1 if yolo else 3)
    for tool, data in (
        ("Edit", {"file_path": "../outside"}),
        ("Edit", {"file_path": ".env"}),
        ("Bash", {"command": "pytest", "dangerouslyDisableSandbox": True}),
    ):
        assert (await opts.can_use_tool(tool, data, None)).behavior == "deny"
    await ask(app, "/panic")
    assert (await opts.can_use_tool("Bash", {"command": "pytest"}, None)).behavior == "deny"


def test_claude_effort_is_optional_and_provider_specific(app):
    path = app.tmp_path / "config/providers.toml"
    path.write_text("[providers.codex]\n[providers.claude]\n")
    registry = build_registry(Settings.load(app.env))
    assert registry.providers["codex"].effort == "low"
    assert registry.providers["claude"].effort is None
    path.write_text('[providers.codex]\n[providers.claude]\nreasoning_effort="max"\n')
    registry = build_registry(Settings.load(app.env))
    assert registry.providers["claude"].effort == "max"
    path.write_text('[providers.codex]\n[providers.claude]\nreasoning_effort="ultra"\n')
    with pytest.raises(ValueError, match="백엔드"):
        Settings.load(app.env)
