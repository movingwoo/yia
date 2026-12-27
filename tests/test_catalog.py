import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

from conftest import message

from yia.core.models import ModelInfo
from yia.health.checks import HealthCheck


def test_nightly_compares_both_offline_bundles_and_preserves_baseline(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/watch_models.py"
    monkeypatch.syspath_prepend(str(script.parent))
    from model_issues import findings

    def run():
        subprocess.run([sys.executable, script], cwd=tmp_path, check=True, timeout=75)
        return (tmp_path / "report.txt").read_text()

    assert not run()
    path = tmp_path / ".watch/models.json"
    baseline = path.read_text()
    catalogs = json.loads(baseline)
    assert set(catalogs) == {"claude", "codex"} and all(catalogs.values())
    added = next(iter(catalogs["codex"]))
    del catalogs["codex"][added]
    catalogs["claude"]["removed-@name"] = ""
    changed = next(iter(catalogs["claude"]))
    catalogs["claude"][changed] = "old default"
    path.write_text(json.dumps(catalogs))
    report = run()
    assert "PRIORITY" in report and f"codex 모델 추가 · {added}" in report
    assert "claude 모델 제외 · removed-" in report and "@name" not in report
    assert f"claude {changed} 설정 변경" in report and path.read_text() == baseline
    summary = f"SDK success, docs success.\n{report}"
    digest = hashlib.sha256(summary.encode()).hexdigest()
    repo = "https://github.com/example/yia"
    body = f"<!-- yia-nightly:{digest} -->\n{summary}\n\n{repo}/actions/runs/123\n"
    targets = findings(body, repo)
    assert targets["codex"]["added"] == [added]
    assert targets["claude"]["removed"] == ["removed-@name"]
    assert targets["claude"]["settings"] == {changed: json.loads(baseline)["claude"][changed]}
    assert not run()


async def test_host_catalog_is_daily_and_extra_checks_do_not_generate_turns(app, monkeypatch):
    monkeypatch.setattr("yia.health.checks.versions", AsyncMock(return_value={"yia": "1"}))
    run = app.fake.run_turn

    async def canary(*args, **kwargs):
        return replace(await run(*args, **kwargs), text="YIA_OK")

    app.fake.run_turn = canary
    notify = AsyncMock()
    health = HealthCheck(app.settings, app.store, app.service, notify)
    base = ModelInfo("first", ("low", "high"), "alias", True, "low")
    app.fake.list_models = AsyncMock(return_value=[base, ModelInfo("old")])
    now = datetime.now(UTC)
    await health.check(now)
    await health.check(now)
    app.fake.list_models.assert_awaited_once()
    assert len(app.fake.history) == 1
    notify.assert_not_awaited()
    app.fake.list_models.return_value = [ModelInfo("old"), replace(base, efforts=("high", "low"))]
    await health.check(now + timedelta(days=1))
    notify.assert_not_awaited()
    app.fake.list_models.return_value = [ModelInfo("new"), replace(base, default_effort="high")]
    await health.check(now + timedelta(days=2))
    notice = notify.await_args.args[0]
    assert "모델 추가 · new" in notice and "모델 제외 · old" in notice
    assert "first 설정 변경" in notice and "/model" in notice
    await health.check(now + timedelta(days=3))
    notify.assert_awaited_once()
    assert len(app.fake.history) == 4


async def test_missing_catalog_never_removes_choices_or_overwrites_success(app):
    health = HealthCheck(app.settings, app.store, app.service, AsyncMock())
    await app.ui.dispatch(message("/model test-codex high"))
    assert not await health.model_changes("codex")
    app.fake.list_models = AsyncMock(side_effect=[[], TimeoutError(), [ModelInfo("next")]])
    for _ in range(2):
        alerts = await health.model_changes("codex")
        assert len(alerts) == 1 and "점검 실패" in alerts[0]
    assert "모델 제외 · test-codex" in "\n".join(await health.model_changes("codex"))
    for models in ([ModelInfo("next")], [ModelInfo("test-codex", ("low",))]):
        app.fake.list_models = AsyncMock(return_value=models)
        await app.ui.dispatch(message("/model"))
        reply = app.bot.send_message.await_args.kwargs["text"]
        assert "목록에 없어요" in reply and "/model default" in reply
    await app.ui.dispatch(message("/status"))
    assert "모델 test-codex" in app.bot.send_message.await_args.kwargs["text"]
    assert not app.fake.history
