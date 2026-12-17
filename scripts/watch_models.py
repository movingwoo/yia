"""Nightly comparison of the model catalogs shipped with the latest SDKs."""

import asyncio
import json
import os
from contextlib import chdir
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from yia.health.catalog import changes, snapshot


async def collect(root):
    from yia.backends.claude import ClaudeBackend
    from yia.backends.codex import CodexBackend

    catalogs = {}
    for backend in (CodexBackend("catalog", root), ClaudeBackend("catalog")):
        try:
            async with asyncio.timeout(30):
                catalogs[backend.provider_id] = snapshot(await backend.list_models())
        finally:
            await backend.close()
    return catalogs


def compare(directory, current):
    directory.mkdir(exist_ok=True)
    path = directory / "models.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    alerts = []
    for name, models in current.items():
        alerts.extend(changes(name, previous.get(name), models))
    path.write_text(json.dumps(current, sort_keys=True, indent=2) + "\n")
    return alerts


def main():
    # This is a standalone CI process. Inspect the bundles without a login or a model turn.
    with TemporaryDirectory() as home, chdir(home):
        keep = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ}
        os.environ.clear()
        os.environ.update(
            keep,
            HOME=home,
            CODEX_HOME=home,
            CLAUDE_CONFIG_DIR=home,
            HTTP_PROXY="http://127.0.0.1:1",
            HTTPS_PROXY="http://127.0.0.1:1",
            DISABLE_AUTOUPDATER="1",
        )
        catalogs = asyncio.run(collect(Path(home)))
    alerts = compare(Path(".watch"), catalogs)
    versions = ", ".join(f"{sdk} {version(sdk)}" for sdk in ("openai-codex", "claude-agent-sdk"))
    print(versions)
    for name, models in catalogs.items():
        print(f"{name} models: {len(models)}")
    report = ""
    if alerts:
        excerpt = "\n".join(alerts)[:6000].replace("@", "＠").replace("\n", "\n    ")
        report = f"PRIORITY 번들 모델 목록 변경 ({versions})\n\n    {excerpt}\n\n"
    Path("report.txt").write_text(report)


if __name__ == "__main__":
    main()
