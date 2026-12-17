import plistlib
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from conftest import message

from yia.health.checks import compare_hosts

ROOT = Path(__file__).resolve().parents[1]


def test_version_heartbeat(tmp_path):
    now = datetime.now(UTC)
    assert compare_hosts(tmp_path, "mac", "1", now)
    assert not compare_hosts(tmp_path, "linux", "1", now)
    assert "불일치" in compare_hosts(tmp_path, "mac", "2", now)[0]
    assert "48시간" in compare_hosts(tmp_path, "linux", "2", now + timedelta(days=3))[0]


async def test_host_headers(app):
    app.ui.settings = replace(app.settings, host="mac")
    await app.ui.dispatch(message("/status"))
    await app.ui.notify("health")
    assert all(
        call.kwargs["text"].startswith("[mac]") for call in app.bot.send_message.await_args_list
    )


def test_unit_and_launchd(tmp_path):
    unit = (ROOT / "deploy/systemd/yia.service").read_text()
    assert "RestartPreventExitStatus=2 3" in unit and "User=yia" in unit
    plist = plistlib.loads((ROOT / "deploy/launchd/com.movingwoo.yia.plist").read_bytes())
    assert plist["KeepAlive"] == {"SuccessfulExit": False}
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    (tmp_path / ".env").write_text("YIA_HOST_NAME=mac\nTELEGRAM_BOT_TOKEN=$(touch unsafe)\n")
    fake = tmp_path / ".venv/bin/yia"
    fake.parent.mkdir(parents=True)
    for code, want in [(2, 0), (3, 0), (0, 0), (1, 1)]:
        fake.write_text(
            '#!/bin/sh\ntest "$YIA_HOST_NAME" = mac || exit 9\nexit ' + str(code) + "\n"
        )
        fake.chmod(0o700)
        got = subprocess.run([tmp_path / "deploy/launchd/run-with-env.sh"], check=False)
        assert got.returncode == want
        assert not (tmp_path / "unsafe").exists()


def test_worker_service_without_env(tmp_path):
    unit = (ROOT / "deploy/systemd/yia.service").read_text()
    assert "EnvironmentFile=-/opt/yia/.env" in unit
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy")
    (tmp_path / "data/tls").mkdir(parents=True)
    (tmp_path / "data/tls/worker.json").write_text("{}")
    fake = tmp_path / ".venv/bin/yia"
    fake.parent.mkdir(parents=True)
    fake.write_text('#!/bin/sh\ntest "$1" = run && touch worker-started\n')
    fake.chmod(0o700)
    subprocess.run([tmp_path / "deploy/launchd/run-with-env.sh"], check=True)
    assert (tmp_path / "worker-started").exists()
