import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from yia.adapters.telegram import TelegramAdapter
from yia.backends.factory import BackendRegistry
from yia.core.models import ModelInfo, SessionKey, TurnInterrupted, TurnOutcome
from yia.core.ports import BackendCapabilities
from yia.core.router import Router
from yia.core.service import ConversationService
from yia.settings import Settings
from yia.storage.sqlite import SQLite


class Fake:
    capabilities = BackendCapabilities(True, True, True, True)
    provider_id = "codex"

    def __init__(self, name="codex"):
        self.provider_id = name
        self.effort = "low" if name == "codex" else None
        self.seq = 0
        self.history = []
        self.context = 80
        self.count = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stopped = set()
        self.failure = None

    async def start(self):
        pass

    async def read_only_policy(self, profile):
        return not profile.writable

    async def close(self):
        pass

    async def thread_model(self, thread_id):
        return "test-model"

    async def list_models(self):
        if self.provider_id == "claude":
            return [ModelInfo("claude-sonnet", ("low", "high"), alias="sonnet")]
        return [ModelInfo("test-codex", ("medium", "high"), default_effort="medium")]

    async def create_thread(self, **kwargs):
        self.seq += 1
        return f"{self.provider_id}-{self.seq}"

    async def run_turn(self, tid, prompt, **kwargs):
        self.history.append((tid, prompt, kwargs))
        if self.failure:
            raise self.failure
        if prompt == "wait":
            self.started.set()
            await self.release.wait()
        if tid in self.stopped:
            self.stopped.remove(tid)
            raise TurnInterrupted
        return TurnOutcome("answer " + prompt, self.context, 10, 40, 100, tid)

    async def compact(self, tid, **kwargs):
        self.count += 1
        return True

    async def interrupt(self, tid):
        self.stopped.add(tid)
        self.release.set()
        return True


def message(text, user=100, chat=100, topic=None):
    return NS(
        effective_user=NS(id=user, is_bot=False),
        callback_query=None,
        message=NS(
            chat=NS(id=chat, type="private" if chat > 0 else "supergroup"),
            message_thread_id=topic,
            is_topic_message=topic is not None,
            text=text,
        ),
    )


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config").mkdir()
    (tmp_path / "config/persona.md").write_text("persona")
    (tmp_path / "config/base_instructions.md").write_text("base")
    env = dict(TELEGRAM_BOT_TOKEN="123:secret", TELEGRAM_ALLOWED_USER_IDS="100,101")
    settings = Settings.load(env)
    fake = Fake()
    store = SQLite(tmp_path / "data/yia.db")
    reg = BackendRegistry({"codex": fake}, {"codex": 2})
    service = ConversationService(store, reg, "owner", "persona", on_metric=store.metric)
    bot = NS(send_message=AsyncMock(), send_document=AsyncMock(), username="yia_bot")
    router = Router(settings, store)
    ui = TelegramAdapter(bot, settings, service, router)
    route = router.resolve(SessionKey("telegram", "100"))
    yield NS(**locals())
    store.close()
