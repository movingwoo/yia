import hashlib
import importlib.util
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = "macos" if sys.platform == "darwin" else "linux"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load(Path("scripts/build_release.py"))
notes = load(Path("scripts/release_notes.py"))
manage = load(Path("deploy/release/manage.py"))
TAG = build.release_tag(ROOT, None)


def test_release_notes_for_package_version(tmp_path):
    result = subprocess.run(
        [sys.executable, ROOT / "scripts/release_notes.py", TAG],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.startswith("<details>\n<summary>")
    assert result.stdout.rstrip().endswith("</details>")
    assert "\n## " not in result.stdout


def test_release_notes_preserve_only_the_matching_entry():
    body = "<details>\n<summary>설치</summary>\n\n- 설치 안내 추가.\n\n</details>"
    changelog = (
        "# 변경 내역\n\n## 0.1.10 - 2026-12-22\n\n- Newer.\n\n"
        f"## 0.1.1 - 2026-12-21\n\n{body}\n\n## 0.1.0 - 2026-12-18\n\n- Older.\n"
    )
    assert notes.release_notes(changelog, "v0.1.1") == body


@pytest.mark.parametrize("entry", ["", "## 1.0.0\n \n", "## 1.0.0\nOne\n## 1.0.0\nTwo\n"])
def test_release_notes_reject_missing_empty_or_duplicate_entries(entry):
    with pytest.raises(ValueError, match="v1.0.0"):
        notes.release_notes(entry + "## 0.9.0\nOlder\n", "v1.0.0")


def test_template_credentials_are_never_packaged(tmp_path, monkeypatch):
    monkeypatch.setattr(
        build, "payload", lambda *_: [(".env.example", b"TELEGRAM_BOT_TOKEN=test-only\n")]
    )
    with pytest.raises(ValueError, match="credentials"):
        build.build(ROOT, tmp_path, NATIVE)
    assert not list(tmp_path.iterdir())


def test_missing_public_release_is_reported():
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    with (
        httpx.Client(transport=transport) as client,
        pytest.raises(ValueError, match="정식 릴리스"),
    ):
        manage.latest(client, TAG, NATIVE)


@pytest.mark.parametrize("platform", ["linux", "macos"])
def test_archive_is_reproducible_and_contains_only_distribution_files(tmp_path, platform):
    with pytest.raises(ValueError, match="Tag"):
        build.build(ROOT, tmp_path, platform, "v1.2.3-rc1")
    archive = build.build(ROOT, tmp_path, platform, TAG)
    content = archive.read_bytes()
    assert archive.name == f"yia-{TAG}-{platform}.tar.gz"
    assert build.build(ROOT, tmp_path, platform).read_bytes() == content
    with tarfile.open(archive) as tar:
        base = f"yia/app/{TAG}/"
        for member in tar:
            assert member.isfile() and member.name.startswith("yia/")
            assert not {".env", ".git", ".venv", "runtime", "data", "__pycache__"} & set(
                Path(member.name).parts
            )
            if member.name.endswith(".sh"):
                assert member.mode == 0o755
        assert set(tar.getnames()) >= {f"yia/{name}" for name in manage.ENTRYPOINTS}
        assert tar.extractfile(base + "LICENSE").read() == (ROOT / "LICENSE").read_bytes()
        assert tar.extractfile(base + "CHANGELOG.md").read() == (ROOT / "CHANGELOG.md").read_bytes()
        assert base + "src/yia/storage/001.sql" in tar.getnames()
        assert base + "config/persona.example.md" in tar.getnames()
        assert base + "config/persona.md" not in tar.getnames()
        assert (base + "deploy/systemd/yia.service" in tar.getnames()) == (platform == "linux")
        assert (base + "deploy/launchd/run-with-env.sh" in tar.getnames()) == (platform == "macos")
        assert json.load(tar.extractfile(base + "release.json")) == {
            "tag": TAG,
            "platform": platform,
        }
        if platform != NATIVE:
            tar.extractall(tmp_path, filter="data")
            got = subprocess.run([tmp_path / "yia/install.sh"], capture_output=True)
            assert got.returncode == 2 and not (tmp_path / "yia/current").exists()


@pytest.mark.parametrize("cached_uv", [False, True])
def test_macos_install_rejects_intel_before_bootstrap(tmp_path, cached_uv):
    with tarfile.open(build.build(ROOT, tmp_path, "macos")) as archive:
        archive.extractall(tmp_path, filter="data")
    root = tmp_path / "yia"
    tools = tmp_path / "bin"
    tools.mkdir()
    uname = tools / "uname"
    uname.write_text('#!/bin/sh\ncase "$1" in -s) echo Darwin ;; -m) echo x86_64 ;; esac\n')
    uname.chmod(0o755)
    if cached_uv:
        (root / ".tools").mkdir()
    for tool in (tools / "curl", (root / ".tools" if cached_uv else tools) / "uv"):
        tool.write_text("#!/bin/sh\ntouch called\nexit 1\n")
        tool.chmod(0o755)
    result = subprocess.run(
        [root / "install.sh"],
        env={"PATH": f"{tools}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2 and "Intel Mac" in result.stderr
    assert not (root / "called").exists() and not (root / "current").exists()


@pytest.mark.parametrize(
    "path,kind",
    [
        ("yia/config/persona.md", tarfile.REGTYPE),
        (f"yia/app/{TAG}/../escape", tarfile.REGTYPE),
        (f"yia/app/{TAG}/link", tarfile.SYMTYPE),
        (f"yia/app/{TAG}/link", tarfile.LNKTYPE),
    ],
)
def test_unsafe_release_is_rejected(tmp_path, path, kind):
    archive = tmp_path / "bad.tar.gz"
    member = tarfile.TarInfo(path)
    member.type = kind
    with tarfile.open(archive, "w:gz") as out:
        out.addfile(member, io.BytesIO())
    with pytest.raises(ValueError):
        manage.unpack(archive, tmp_path, TAG, NATIVE)
    assert not (tmp_path / "escape").exists()


def test_service_registration_uses_the_installing_account(tmp_path, monkeypatch):
    root = tmp_path / "with spaces"
    shutil.copytree(ROOT / "deploy", root / "deploy")
    monkeypatch.chdir(root)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", run)
    manage.register("linux")
    service = tmp_path / ".config/systemd/user/yia.service"
    content = service.read_text()
    assert "User=yia" not in content and "WantedBy=default.target" in content
    assert f'ExecStart="{root}/.venv/bin/yia" run' in content
    assert commands[-2:] == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "yia.service"],
    ]
    service.write_text("another installation")
    with pytest.raises(ValueError):
        manage.register("linux")
    assert service.read_text() == "another installation"
    manage.register("macos")
    plist = plistlib.loads((tmp_path / "Library/LaunchAgents/com.movingwoo.yia.plist").read_bytes())
    assert plist["WorkingDirectory"] == str(root)
    assert plist["ProgramArguments"] == [str(root / "deploy/launchd/run-with-env.sh")]


def public_release(archive, tag=TAG, digest=None):
    data = archive.read_bytes()
    name = f"yia-{tag}-{NATIVE}.tar.gz"

    def handler(request):
        assert "authorization" not in request.headers
        if request.url.host == "api.github.com":
            assert request.url.path == "/repos/movingwoo/yia/releases/latest"
            return httpx.Response(
                200,
                json={
                    "tag_name": tag,
                    "assets": [
                        {
                            "name": name,
                            "digest": "sha256:" + (digest or hashlib.sha256(data).hexdigest()),
                        }
                    ],
                },
            )
        assert (
            str(request.url) == f"https://github.com/movingwoo/yia/releases/download/{tag}/{name}"
        )
        return httpx.Response(200, content=data)

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def installation(tmp_path, monkeypatch):
    archive = build.build(ROOT, tmp_path, NATIVE)
    monkeypatch.chdir(tmp_path)
    old = Path("app/v0.0.0")
    old.mkdir(parents=True)
    (old / "release.json").write_text(json.dumps({"platform": NATIVE, "tag": old.name}))
    Path("current").symlink_to(old)
    for name in manage.LINKS:
        Path(name).symlink_to(Path("current") / name)
    for name, content in [
        (".env", "YIA_HOST_NAME=myserver"),
        ("config/persona.md", "custom"),
        ("data/yia.db", "state"),
        ("runtime/job", "pending"),
    ]:
        p = Path(name)
        p.parent.mkdir(exist_ok=True)
        p.write_text(content)
    return archive


def test_update_check_no_downgrade_and_hash_mismatch(installation, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "must-not-be-sent")
    with public_release(installation, digest="0" * 64) as client:
        manage.update(client, True)
        assert manage.latest(client, "v999999.0.0", NATIVE) is None
        with pytest.raises(ValueError, match="SHA-256"):
            manage.update(client, False)
    assert list(Path("app").iterdir()) == [Path("app/v0.0.0")]


@pytest.mark.parametrize(
    "running,fail", [(False, None), (True, None), (True, "prepare"), (True, "start")]
)
def test_update_preserves_state_and_rolls_back(installation, monkeypatch, running, fail):
    events = []
    active = running

    def mock(cmd, **kwargs):
        nonlocal active
        if cmd[-1] == "status":
            return subprocess.CompletedProcess(
                cmd, 0 if active else 1, stdout="running pid=3" if active else "stopped"
            )
        if cmd[-1] == "--prepare":
            assert active == running
            events.append("prepare")
            if fail == "prepare":
                raise subprocess.CalledProcessError(1, cmd)
        elif cmd[-1] == "sync-env":
            assert not active
            Path(".env").write_text(Path(".env").read_text() + "\nNEW=1")
            Path("data/env-template.json").write_text("{}")
        elif cmd[0] == "./stop.sh":
            active = False
            events.append("stop")
        elif cmd[0] == "./start.sh":
            events.append("start")
            if fail == "start" and Path("current").readlink().name == TAG:
                raise subprocess.CalledProcessError(2, cmd)
            active = True
        else:
            pytest.fail(str(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", mock)
    monkeypatch.setattr(manage.time, "sleep", lambda _: None)
    with public_release(installation) as client:
        if fail:
            with pytest.raises(subprocess.CalledProcessError):
                manage.update(client, False)
            assert Path("current").readlink() == Path("app/v0.0.0")
            assert not Path("data/env-template.json").exists()
            assert not Path("app", TAG).exists()
            assert Path(".env").read_text() == "YIA_HOST_NAME=myserver"
        else:
            manage.update(client, False)
            assert Path("current").readlink() == Path("app", TAG)
            assert os.access("current/bin/update.sh", os.X_OK)
            assert Path(".env").read_text().startswith("YIA_HOST_NAME=myserver")
    assert events[0] == "prepare"
    if fail == "prepare" or not running:
        assert events == ["prepare"]
    else:
        assert events[1] == "stop" and events[-1] == "start"
    assert active == running
    assert Path("config/persona.md").read_text() == "custom"
    assert Path("data/yia.db").read_text() == "state"
    assert Path("runtime/job").read_text() == "pending"
