"""Use disposable checkouts only. No developer credentials are needed."""

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from yia import cli, envsync
from yia.envsync import BASELINE, LOCAL, TEMPLATE
from yia.settings import WORKER_FIELDS, WORKER_PROFILE, Settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def checkout(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def command(*args):
    return subprocess.run(
        [sys.executable, "-m", "yia", *args],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(Path.cwd())},
        timeout=10,
    )


def test_sync_cli_bootstraps_from_shipped_example_and_repeats_without_writes():
    TEMPLATE.write_bytes((ROOT / TEMPLATE).read_bytes())
    assert command("sync-env", "--check").returncode == 1
    assert not LOCAL.exists() and not BASELINE.exists()
    assert command("sync-env").returncode == 0
    assert LOCAL.read_bytes() == TEMPLATE.read_bytes()
    assert stat.S_IMODE(LOCAL.stat().st_mode) == stat.S_IMODE(BASELINE.stat().st_mode) == 0o600
    files = [LOCAL, BASELINE]
    before = [p.stat().st_ino for p in files]
    assert command("sync-env", "--check").returncode == 0
    assert envsync.run() == 0
    assert [p.stat().st_ino for p in files] == before


def test_add_missing_only_and_preserve_comments_blank_and_literal_values(capsys):
    TEMPLATE.write_text(
        "TELEGRAM_BOT_TOKEN=\nYIA_MODE=standalone\nYIA_NOTIFY_TARGET=default\n"
        "# new setting\nYIA_PEERS=\n"
    )
    secret = "test-secret#x=y $(touch unsafe)"
    original = (
        f"# custom\r\nTELEGRAM_BOT_TOKEN={secret}\r\nYIA_MODE=auto\r\n"
        "YIA_NOTIFY_TARGET=\r\nLOCAL_ONLY=not-public"
    )
    LOCAL.write_bytes(original.encode())
    LOCAL.chmod(0o644)
    assert envsync.run(check=True) == 1
    assert LOCAL.read_bytes() == original.encode()
    assert stat.S_IMODE(LOCAL.stat().st_mode) == 0o644
    assert envsync.run() == 0
    assert LOCAL.read_bytes() == (original + "\r\n# new setting\r\nYIA_PEERS=\r\n").encode()
    assert stat.S_IMODE(LOCAL.stat().st_mode) == 0o600
    assert not Path("unsafe").exists()
    assert envsync.run(check=True) == 0
    out, err = capsys.readouterr()
    assert "YIA_PEERS" in out and "LOCAL_ONLY" in out
    for value in (secret, "not-public", hashlib.sha256(secret.encode()).hexdigest()):
        assert value not in out + err + BASELINE.read_text()


def test_detect_template_changes_rename_and_explicitly_adopt_new_default(capsys):
    TEMPLATE.write_text("YIA_NODE=linux\nYIA_HUB_PORT=9743\nYIA_OLD=legacy\n")
    LOCAL.write_text("YIA_NODE=mac\nYIA_HUB_PORT=9999\nYIA_OLD=private\n")
    assert envsync.run() == 0
    original, baseline = LOCAL.read_bytes(), BASELINE.read_bytes()
    TEMPLATE.write_text(
        "# @rename YIA_NODE YIA_HOST_NAME\nYIA_HOST_NAME=linux\nYIA_HUB_PORT=9820\n"
    )
    assert envsync.run(startup=True) == 1
    err = capsys.readouterr().err
    assert "YIA_NODE" in err and "YIA_HOST_NAME" in err and "YIA_OLD" in err
    assert "기본값 변경 감지 YIA_HUB_PORT" in err
    assert "9999" not in err and "private" not in err
    assert LOCAL.read_bytes() == original and BASELINE.read_bytes() == baseline
    assert envsync.run() == 0
    assert LOCAL.read_text() == "YIA_HOST_NAME=mac\nYIA_HUB_PORT=9999\nYIA_OLD=private\n"
    assert envsync.run(startup=True) == 0
    assert not capsys.readouterr().err
    assert command("sync-env", "--use-default", "YIA_HUB_PORT", "--check").returncode == 1
    assert "YIA_HUB_PORT=9999" in LOCAL.read_text()
    assert command("sync-env", "--use-default", "YIA_HUB_PORT").returncode == 0
    assert LOCAL.read_text() == "YIA_HOST_NAME=mac\nYIA_HUB_PORT=9820\nYIA_OLD=private\n"


def test_startup_reports_new_template_key_that_already_has_a_local_value(capsys):
    TEMPLATE.write_text("YIA_MODE=standalone\n")
    LOCAL.write_text("YIA_MODE=auto\nYIA_PEERS=private\n")
    assert envsync.run() == 0
    before = BASELINE.read_bytes()
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_PEERS=\n")
    assert envsync.sync(startup=True) == 1
    assert BASELINE.read_bytes() == before
    err = capsys.readouterr().err
    assert "YIA_PEERS" in err and "private" not in err and "변경 없음" not in err


@pytest.mark.parametrize(
    "local",
    [
        "YIA_PORT=hidden\nYIA_PORT=hidden\n",
        "YIA_OLD=hidden\nYIA_PORT=hidden\n",
        "bad entry hidden\n",
    ],
)
def test_invalid_or_ambiguous_input_is_not_rewritten_or_logged(local, capsys):
    LOCAL.write_text(local)
    TEMPLATE.write_text("# @rename YIA_OLD YIA_PORT\nYIA_PORT=42\n")
    assert envsync.run() == 2
    assert LOCAL.read_text() == local and not BASELINE.exists()
    assert "hidden" not in capsys.readouterr().err


def test_cannot_reset_tokens_or_replace_symlinks_and_concurrent_edits(capsys):
    TEMPLATE.write_text("TELEGRAM_BOT_TOKEN=\nYIA_GITHUB_TOKEN=\n")
    target = Path("target")
    target.write_text("TELEGRAM_BOT_TOKEN=hidden\n")
    LOCAL.symlink_to(target)
    assert envsync.run() == 2
    assert LOCAL.is_symlink() and target.read_text() == "TELEGRAM_BOT_TOKEN=hidden\n"
    LOCAL.unlink()
    LOCAL.write_bytes(target.read_bytes())
    for key in ("TELEGRAM_BOT_TOKEN", "YIA_GITHUB_TOKEN"):
        assert envsync.run(use_default=[key]) == 2
        assert LOCAL.read_bytes() == target.read_bytes()
    previous = LOCAL.stat()
    LOCAL.write_text("TELEGRAM_BOT_TOKEN=updated\n")
    with pytest.raises(envsync.ConfigError):
        envsync.write_private(LOCAL, "wrong", previous)
    assert "updated" in LOCAL.read_text()
    assert not BASELINE.exists()
    assert "hidden" not in capsys.readouterr().err


def test_worker_without_env_or_with_partial_overrides_keeps_profile():
    WORKER_PROFILE.parent.mkdir(parents=True)
    WORKER_PROFILE.write_text("{}")
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_HOST_NAME=linux\nYIA_HUB_PORT=9743\n")
    assert envsync.run() == 0
    assert not LOCAL.exists() and not BASELINE.exists()
    LOCAL.write_text("YIA_WORKSPACE_DIR=/work\n")
    assert envsync.run() == 0
    assert (
        LOCAL.read_text()
        == "YIA_WORKSPACE_DIR=/work\nYIA_MODE=worker\nYIA_HOST_NAME=\nYIA_HUB_PORT=\n"
    )


@pytest.fixture
def restored_worker(app):
    TEMPLATE.write_bytes((ROOT / TEMPLATE).read_bytes())
    for name in ("providers", "projects"):
        Path(f"config/{name}.toml").write_bytes((ROOT / f"config/{name}.example.toml").read_bytes())
    assert envsync.run() == 0
    profile = dict(
        YIA_HOST_NAME="restored",
        YIA_HUB_ADDRESS="hub.invalid",
        YIA_HUB_PORT="9876",
        TELEGRAM_ALLOWED_USER_IDS="12345",
        YIA_GROUP_ID="-222",
        YIA_GENERAL_TOPIC_ID="1",
        YIA_NOTIFY_TARGET="-222:3",
    )
    WORKER_PROFILE.parent.mkdir(parents=True)
    WORKER_PROFILE.write_text(json.dumps(profile))
    return profile


def test_restoring_registered_worker_after_fresh_install(restored_worker, monkeypatch, capsys):
    original = LOCAL.read_bytes()
    assert envsync.run(check=True) == envsync.run(startup=True) == 1
    assert LOCAL.read_bytes() == original
    assert envsync.run() == 0
    values = envsync.parse(LOCAL.read_text(), LOCAL)
    assert values["YIA_MODE"] == "worker"
    assert all(values[key] == "" for key in WORKER_FIELDS)
    assert envsync.run(check=True) == 0
    out, err = capsys.readouterr()
    for private in ("restored", "hub.invalid", "12345"):
        assert private not in out + err + LOCAL.read_text() + BASELINE.read_text()
    monkeypatch.setattr(os, "environ", values)
    cfg = Settings.load()
    assert (cfg.mode, cfg.host, cfg.hub_address, cfg.hub_port) == (
        "worker",
        "restored",
        "hub.invalid",
        9876,
    )
    assert cfg.users == {12345} and cfg.notify == "-222:3" and not cfg.token


@pytest.mark.parametrize(
    "key,value",
    [
        ("YIA_HOST_NAME", "Bad Host"),
        ("YIA_HUB_ADDRESS", ""),
        ("YIA_HUB_ADDRESS", "  "),
        ("YIA_HUB_PORT", ""),
        ("YIA_HUB_PORT", "invalid"),
        ("YIA_HUB_PORT", "65536"),
        ("TELEGRAM_ALLOWED_USER_IDS", "12345,0"),
        ("TELEGRAM_ALLOWED_USER_IDS", "invalid"),
        ("YIA_GROUP_ID", "222"),
        ("YIA_GENERAL_TOPIC_ID", "2"),
        ("YIA_NOTIFY_TARGET", "-333:3"),
        ("YIA_NOTIFY_TARGET", "99999"),
    ],
)
def test_invalid_worker_values_do_not_change_settings(restored_worker, key, value, capsys):
    WORKER_PROFILE.write_text(json.dumps({**restored_worker, key: value}))
    BASELINE.write_text("{}")
    before = {p: (p.stat().st_ino, p.read_bytes()) for p in (LOCAL, BASELINE, WORKER_PROFILE)}
    capsys.readouterr()
    for check in (True, False):
        assert envsync.run(check=check) == 2
        assert {p: (p.stat().st_ino, p.read_bytes()) for p in before} == before
    out, err = capsys.readouterr()
    assert "worker.json" in err
    assert all(private not in out + err for private in ("invalid", "12345", "Bad Host", "-333"))


@pytest.mark.parametrize(
    "original",
    [
        "YIA_MODE=standalone\nYIA_HOST_NAME=linux\n# local\n",
        "YIA_MODE=auto\nYIA_HOST_NAME=linux\n",
        "YIA_MODE=standalone\nYIA_HOST_NAME=custom\n",
    ],
)
def test_restoring_worker_never_overrides_edited_local_settings(original):
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_HOST_NAME=linux\n")
    LOCAL.write_text(original)
    WORKER_PROFILE.parent.mkdir(parents=True)
    WORKER_PROFILE.write_text("{}")
    assert envsync.run() == 0
    assert LOCAL.read_text() == original


def test_invalid_restored_profile_leaves_fresh_template_untouched(capsys):
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_HOST_NAME=linux\n")
    assert envsync.run() == 0
    WORKER_PROFILE.parent.mkdir(parents=True)
    WORKER_PROFILE.write_text('{"private":"hidden"}')
    assert envsync.run() == 2
    assert LOCAL.read_bytes() == TEMPLATE.read_bytes()
    err = capsys.readouterr().err
    assert "worker.json" in err and "hidden" not in err


@pytest.mark.parametrize("action", ["start", "run"])
def test_startup_warns_before_required_config_error_and_never_syncs(action):
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_PEERS=\n")
    LOCAL.write_text("YIA_MODE=auto\nLOCAL_ONLY=hidden\n")
    result = command(action)
    assert result.returncode == 2
    assert "YIA_PEERS" in result.stderr and "sync-env" in result.stderr
    assert "TELEGRAM_BOT_TOKEN" in result.stderr and "TELEGRAM_ALLOWED_USER_IDS" in result.stderr
    assert "hidden" not in result.stdout + result.stderr
    assert LOCAL.read_text() == "YIA_MODE=auto\nLOCAL_ONLY=hidden\n"
    assert not BASELINE.exists()


def test_startup_drift_is_advisory_and_existing_process_environment_wins(app, monkeypatch, capsys):
    TEMPLATE.write_text("YIA_MODE=standalone\nYIA_PEERS=\n")
    LOCAL.write_text("YIA_MODE=worker\n")
    for key, value in app.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("YIA_MODE", "auto")
    monkeypatch.setattr(sys, "argv", ["yia", "start"])
    monkeypatch.setattr(cli.lifecycle, "start", lambda: 0)
    assert cli.main() == 0
    assert os.getenv("YIA_MODE") == "auto"
    assert "YIA_PEERS" in capsys.readouterr().err
    assert not BASELINE.exists()
