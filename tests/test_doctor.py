import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from yia import doctor, envsync
from yia.backends.factory import BackendRegistry
from yia.cluster import tls
from yia.core.models import ProviderUnavailable
from yia.settings import WORKER_PROFILE

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", {"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
    monkeypatch.setattr(doctor, "service_files", lambda: [])
    Path("config").mkdir()
    for name in (
        "base_instructions.md",
        "persona.example.md",
        "projects.example.toml",
        "providers.example.toml",
    ):
        shutil.copy(ROOT / "config" / name, Path("config") / name.replace(".example.", "."))
    shutil.copy(ROOT / ".env.example", envsync.TEMPLATE)
    assert envsync.run() == 0
    envsync.LOCAL.write_text(
        envsync.LOCAL.read_text()
        .replace("TELEGRAM_BOT_TOKEN=", "TELEGRAM_BOT_TOKEN=1:private")
        .replace("TELEGRAM_ALLOWED_USER_IDS=", "TELEGRAM_ALLOWED_USER_IDS=12345")
        .replace("YIA_GITHUB_TOKEN=", "YIA_GITHUB_TOKEN=private")
    )
    return tmp_path


def test_doctor_cli_checks_install_without_starting_or_writing(install):
    def snapshot():
        return {p: p.stat().st_mtime_ns for p in install.rglob("*")}

    before = snapshot()
    result = subprocess.run(
        [sys.executable, "-m", "yia", "doctor", "--skip-login"],
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result
    assert "standalone" in result.stdout and "기동 시 생성" in result.stdout
    assert "점검 생략" in result.stdout and "자동 시작" in result.stdout
    assert "private" not in result.stdout + result.stderr
    assert "12345" not in result.stdout + result.stderr
    assert before == snapshot()


def test_doctor_reports_drift_without_syncing(install, capsys):
    before = envsync.LOCAL.read_bytes()
    envsync.TEMPLATE.write_text(envsync.TEMPLATE.read_text() + "YIA_NEW=private\n")
    assert doctor.diagnose(skip_login=True) == 1
    out, err = capsys.readouterr()
    assert "YIA_NEW" in out and "sync-env" in out and "private" not in out + err
    assert envsync.LOCAL.read_bytes() == before


@pytest.mark.parametrize(
    "setting,expected",
    [
        ("TELEGRAM_BOT_TOKEN=", "TELEGRAM_BOT_TOKEN"),
        ("TELEGRAM_ALLOWED_USER_IDS=", "TELEGRAM_ALLOWED_USER_IDS"),
        ("YIA_TIMEZONE=private", "YIA_TIMEZONE"),
        ("YIA_PERSONA_FILE=private", "YIA_PERSONA_FILE"),
        ("YIA_PROVIDERS_FILE=private", "YIA_PROVIDERS_FILE"),
        ("YIA_WORKSPACE_DIR=config/persona.md", "YIA_WORKSPACE_DIR"),
        ("YIA_WORKSPACE_DIR=config/persona.md/sub", "YIA_WORKSPACE_DIR"),
        ("OPENAI_API_KEY=private", "OPENAI_API_KEY"),
        ("PATH=$(touch private)", "PATH"),
    ],
)
def test_doctor_invalid_settings_are_safe(install, setting, expected, monkeypatch, capsys):
    key = setting.partition("=")[0]
    lines = [s for s in envsync.LOCAL.read_text().splitlines() if not s.startswith(key + "=")]
    envsync.LOCAL.write_text("\n".join([*lines, setting, ""]))
    monkeypatch.setattr(doctor, "build_registry", lambda _: pytest.fail("unexpected login"))
    assert doctor.diagnose(skip_login=True) == 2
    out, err = capsys.readouterr()
    assert expected in out + err and "private" not in out + err
    assert not Path("private").exists()


def test_doctor_rejects_api_auth_before_login_and_refuses_env_link(install, monkeypatch, capsys):
    monkeypatch.setattr(doctor, "build_registry", lambda _: pytest.fail("unexpected login"))
    os.environ["CLAUDE_CODE_USE_BEDROCK"] = "true"
    assert doctor.diagnose() == 2
    assert "CLAUDE_CODE_USE_BEDROCK" in capsys.readouterr().out
    envsync.LOCAL.rename("private")
    envsync.LOCAL.symlink_to("private")
    assert doctor.diagnose() == 2
    out, err = capsys.readouterr()
    assert "심볼릭 링크" in err and "private" not in out + err


def test_doctor_uses_only_enabled_backends(install, monkeypatch):
    Path("config/providers.toml").write_text(
        "[providers.codex]\nenabled = true\n[providers.claude]\nenabled = false\n"
    )
    codex = AsyncMock()
    monkeypatch.setattr("yia.backends.codex.CodexBackend", lambda *args: codex)
    monkeypatch.setattr("yia.backends.claude.ClaudeBackend", lambda *args: pytest.fail("disabled"))
    assert doctor.diagnose() == 0
    codex.start.assert_awaited_once()
    codex.close.assert_awaited_once()


@pytest.mark.parametrize("failure", [None, ProviderUnavailable("auth"), RuntimeError("private")])
def test_doctor_only_queries_accounts_and_closes_providers(install, monkeypatch, capsys, failure):
    secrets = {"TELEGRAM_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "YIA_GITHUB_TOKEN"}
    os.environ.update(dict.fromkeys(secrets, "private"))
    with envsync.LOCAL.open("a") as file:
        file.write("CLAUDE_CODE_OAUTH_TOKEN=private\n")
    providers = {name: AsyncMock() for name in ("codex", "claude")}
    providers["codex"].start.side_effect = failure

    def build(config):
        assert not secrets.intersection(os.environ)
        assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "private"
        assert os.environ["DISABLE_AUTOUPDATER"] == "1"
        assert config.workspace_dir.is_dir()
        assert config.providers.keys() == providers.keys()
        return BackendRegistry(providers, dict.fromkeys(providers, 1))

    monkeypatch.setattr(doctor, "build_registry", build)
    assert doctor.diagnose() == (2 if failure else 0)
    for provider in providers.values():
        provider.start.assert_awaited_once()
        provider.close.assert_awaited_once()
        provider.run_turn.assert_not_called()
        provider.create_thread.assert_not_called()
    out, err = capsys.readouterr()
    assert "codex" in out and "[정상] claude" in out and "private" not in out + err


def test_doctor_registered_worker_without_env_needs_existing_tls(install, capsys):
    envsync.LOCAL.unlink()
    WORKER_PROFILE.parent.mkdir(parents=True)
    WORKER_PROFILE.write_text(
        json.dumps(
            dict(
                YIA_HOST_NAME="client",
                YIA_HUB_ADDRESS="private",
                YIA_HUB_PORT="9876",
                TELEGRAM_ALLOWED_USER_IDS="12345",
                YIA_GROUP_ID="0",
                YIA_GENERAL_TOPIC_ID="0",
                YIA_NOTIFY_TARGET="12345",
            )
        )
    )
    assert doctor.diagnose(skip_login=True) == 2
    assert not (tls.ROOT / "local.key").exists()
    tls.generate()
    tls.generate(install / "hub")
    shutil.copy(install / "hub/local.crt", tls.ROOT / "hub.crt")
    assert doctor.diagnose(skip_login=True) == 0
    out, err = capsys.readouterr()
    assert "worker" in out and "인증서" in out
    assert "private" not in out + err and "12345" not in out + err
    assert not envsync.LOCAL.exists()


@pytest.mark.parametrize("name", ["yia.service", "com.movingwoo.yia.plist"])
def test_service_registration_is_local_and_read_only(install, name, monkeypatch, capsys):
    path = install / name
    monkeypatch.setattr(doctor, "service_files", lambda: [("service", path)])
    assert doctor.check_services() == 0
    for root, expected in [(install, 0), (install / "old private", 1)]:
        if name.endswith(".plist"):
            data = plistlib.dumps({"WorkingDirectory": str(root)})
        else:
            data = f"[Service]\nWorkingDirectory={root}\n".encode()
        path.write_bytes(data)
        assert doctor.check_services() == expected
        assert path.read_bytes() == data
    path.write_bytes(b"private")
    assert doctor.check_services() == 1
    out, err = capsys.readouterr()
    assert "다른 설치 폴더" in out and "private" not in out + err
