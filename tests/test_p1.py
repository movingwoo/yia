import asyncio
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import claude_agent_sdk as sdk
import pytest
from conftest import Fake, message

from yia.backends.claude import ClaudeBackend
from yia.backends.factory import BackendRegistry
from yia.core.models import SessionKey
from yia.core.router import Router
from yia.settings import Provider, Settings


async def test_switch_and_resume(app):
    claude = Fake("claude")
    app.service.registry = BackendRegistry(
        {"codex": app.fake, "claude": claude}, {"codex": 2, "claude": 1}
    )
    settings = replace(app.settings, providers={"codex": Provider(), "claude": Provider()})
    app.ui.router = Router(settings, app.store)
    for text in ("a", "/remember tea", "/use claude", "b", "/use codex", "c", "/use claude"):
        await app.ui.dispatch(message(text))
    assert [call[0] for call in app.fake.history] == ["codex-1", "codex-1"]
    assert "tea" in claude.history[0][2]["developer_instructions"]
    assert Router(settings, app.store).resolve(app.route.key).provider == "claude"
    slow = asyncio.create_task(app.ui.dispatch(message("wait")))
    await asyncio.wait_for(claude.started.wait(), 2)
    await app.ui.dispatch(message("/stop"))
    await asyncio.wait_for(slow, 2)
    assert claude.seq == 1


def test_config_defaults_and_disabled(app):
    path = app.tmp_path / "providers.toml"
    path.write_text('[routing]\ndefault="claude"\n[providers.claude]\nenabled=true\n')
    cfg = Settings.load({**app.env, "YIA_PROVIDERS_FILE": str(path)})
    router = Router(cfg, app.store)
    assert router.resolve(app.route.key).provider == "codex"
    assert router.resolve(SessionKey("telegram", "102")).provider == "claude"
    path.write_text("[providers.codex]\nenabled=false\n")
    with pytest.raises(ValueError):
        Settings.load({**app.env, "YIA_PROVIDERS_FILE": str(path)})


async def test_real_sdk_contract_and_mapping(app):
    result = sdk.ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="real-1",
        result="ok",
        usage=dict(
            input_tokens=50,
            cache_creation_input_tokens=20,
            cache_read_input_tokens=10,
            output_tokens=6,
        ),
    )

    async def messages():
        yield result

    client = NS(
        query=AsyncMock(),
        receive_response=messages,
        get_context_usage=AsyncMock(return_value={"totalTokens": 160, "maxTokens": 200}),
    )
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = client
    backend = ClaudeBackend("base", client_factory=factory)
    backend.start = AsyncMock()
    app.service.registry = BackendRegistry({"claude": backend}, {"claude": 1})
    route = replace(app.route, provider="claude")
    outcome = await app.service.turn(route, "hi")
    opts = factory.call_args.kwargs["options"]
    assert opts.resume is None and opts.cli_path.exists()
    assert opts.setting_sources == [] and opts.permission_mode == "dontAsk"
    assert set(opts.tools) == {"WebSearch", "WebFetch"} and "Bash" in opts.disallowed_tools
    assert opts.strict_mcp_config and outcome.occupancy == 0.8 and outcome.input_tokens == 80
    assert app.store.get(route).thread_id == "real-1"
    result.session_id = "real-2"
    await app.service.turn(route, "again")
    assert factory.call_args.kwargs["options"].resume == "real-1"
    assert app.store.get(route).thread_id == "real-2"
    assert "미지원" in await app.service.command(route, "compact")
