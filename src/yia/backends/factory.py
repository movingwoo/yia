import asyncio
import os
import time
from collections import Counter
from contextlib import asynccontextmanager

from yia.core.models import ProviderUnavailable
from yia.core.ports import BrainBackend


def prepare_model_environment():
    for name in ("TELEGRAM_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "YIA_GITHUB_TOKEN"):
        os.environ.pop(name, None)
    os.environ["DISABLE_AUTOUPDATER"] = "1"


class BackendRegistry:
    def __init__(self, providers: dict[str, BrainBackend], limits: dict[str, int]):
        self.providers = providers
        self.slots = {p: asyncio.Semaphore(limits[p]) for p in providers}
        self.starting = {p: asyncio.Lock() for p in providers}
        self.ready = set()
        self.failures = Counter()
        self.unavailable = {}

    def available(self, name):
        return name in self.providers and self.unavailable.get(name, 0) <= time.monotonic()

    async def close(self):
        await asyncio.gather(*(p.close() for p in self.providers.values()), return_exceptions=True)

    @asynccontextmanager
    async def acquire(self, name: str):
        if name not in self.providers:
            raise ProviderUnavailable("disabled")
        async with self.slots[name]:
            provider = self.providers[name]
            if not self.available(name):
                raise ProviderUnavailable("unavailable")
            try:
                async with self.starting[name]:
                    if name not in self.ready:
                        await provider.start()
                        self.ready.add(name)
                yield provider
            except ProviderUnavailable:
                self.ready.discard(name)
                self.failures[name] += 1
                if self.failures[name] >= 2:
                    self.unavailable[name] = time.monotonic() + 300
                raise
            else:
                self.failures[name] = 0
                self.unavailable.pop(name, None)


def build_registry(settings):
    providers = {}
    for name, config in settings.providers.items():
        if name == "codex":
            from .codex import CodexBackend

            providers[name] = CodexBackend(
                settings.base, settings.workspace_dir, config.model, config.reasoning_effort
            )
        elif name == "claude":
            from .claude import ClaudeBackend

            providers[name] = ClaudeBackend(
                settings.base,
                config.model,
                approval_timeout=settings.timeout,
                effort=config.reasoning_effort,
            )
    return BackendRegistry(
        providers, {name: item.max_concurrent for name, item in settings.providers.items()}
    )
