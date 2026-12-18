"""Manage one extracted YIA installation. Run from its root via install.sh or update.sh."""

import argparse
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import httpx

REPO = "movingwoo/yia"
CURRENT = Path("current")
LINKS = (".venv", ".env.example", "scripts", "deploy", "LICENSE", "README.md", "doc")
ENTRYPOINTS = ("install.sh", "update.sh", "login.sh", "start.sh", "stop.sh", "status.sh")
AGENT = "com.movingwoo.yia"
MAX_ARCHIVE = 32 * 1024 * 1024


def version(tag):
    if not isinstance(tag, str) or not re.fullmatch(
        r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", tag
    ):
        raise ValueError("릴리스 태그 형식이 잘못되었습니다.")
    return tuple(map(int, tag[1:].split(".")))


def metadata(payload):
    info = json.loads((payload / "release.json").read_text())
    tag, platform = info["tag"], info["platform"]
    version(tag)
    if payload.name != tag or {"linux": "linux", "darwin": "macos"}[sys.platform] != platform:
        raise ValueError("배포판 버전 또는 운영체제가 일치하지 않습니다.")
    return tag, platform


def link_to(target, destination):
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        link = Path(tmp) / "link"
        link.symlink_to(target)
        link.replace(destination)


def switch(payload):
    # Keep script paths stable for service managers. The only live pointer is current.
    link_to(payload, CURRENT)


def configure():
    for directory in ("config", "runtime", "data"):
        path = Path(directory)
        if path.is_symlink():
            raise ValueError(f"{path} 디렉터리를 확인하세요.")
        path.mkdir(mode=0o700, exist_ok=True)
    for src in (CURRENT / "config").iterdir():
        # Keep both the shipped examples and the user's editable copies.
        for name in {src.name, src.name.replace(".example.", ".")}:
            target = Path("config", name)
            if not target.exists() and not target.is_symlink():
                with target.open("xb") as output:
                    output.write(src.read_bytes())
    subprocess.run([".venv/bin/yia", "sync-env"], check=True)


def register(platform):
    root = str(Path.cwd())
    if platform == "macos":
        target = Path.home() / "Library/LaunchAgents" / f"{AGENT}.plist"
        template = plistlib.loads((Path("deploy/launchd") / target.name).read_bytes())
        template.update(
            WorkingDirectory=root,
            ProgramArguments=[root + "/deploy/launchd/run-with-env.sh"],
            StandardOutPath=root + "/runtime/yia.log",
            StandardErrorPath=root + "/runtime/yia.log",
        )
        content = plistlib.dumps(template)
    else:
        # Use a per-user unit. Never install a privileged service from a user-writable tree.
        if any(c in root for c in '\n\r"\\%$'):
            raise ValueError("systemd 사용자 서비스에 사용할 수 없는 설치 경로입니다.")
        system = subprocess.run(
            ["systemctl", "--system", "show", "-p", "WorkingDirectory", "--value", "yia.service"],
            capture_output=True,
            text=True,
        )
        if system.stdout.strip() == root:
            raise ValueError("이미 이 경로에 시스템 서비스가 등록되어 있습니다.")
        target = (
            Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
            / "systemd/user/yia.service"
        )
        template = Path("deploy/systemd/yia.service").read_text()
        content = (
            template.replace("User=yia\n", "")
            .replace(
                "ExecStart=/opt/yia/.venv/bin/yia run", 'ExecStart="/opt/yia/.venv/bin/yia" run'
            )
            .replace("multi-user.target", "default.target")
            .replace("/opt/yia", root)
        ).encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink() or (target.exists() and target.read_bytes() != content):
        raise ValueError(f"다른 서비스 설정이 있습니다. {target}")
    if not target.exists():
        with target.open("xb") as fp:
            fp.write(content)
    if platform == "linux":
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "yia.service"], check=True)
    print(f"자동 시작 설정 완료 · {target}")


def install(payload, service):
    tag, platform = metadata(payload)
    if CURRENT.is_symlink():
        if CURRENT.resolve() != payload.resolve():
            raise ValueError("이미 설치되어 있습니다. ./update.sh를 사용하세요.")
    elif CURRENT.exists():
        raise ValueError("current 경로가 이미 사용 중입니다.")
    for name in LINKS:
        p = Path(name)
        if (p.exists() or p.is_symlink()) and not (
            p.is_symlink() and p.readlink() == CURRENT / name
        ):
            raise ValueError(f"기존 {name} 경로를 보존했습니다. 새 폴더에 설치하세요.")
    # The archive has regular top-level scripts so install.sh works before current exists.
    # Point them at the active version so future upgrades also refresh the launchers.
    (payload / "bin").mkdir(exist_ok=True)
    for name in ENTRYPOINTS:
        if not Path(name).is_symlink():
            shutil.copy2(name, payload / "bin" / name)
    switch(payload)
    for name in ENTRYPOINTS:
        link_to(CURRENT / "bin" / name, Path(name))
    for name in LINKS:
        if not Path(name).is_symlink():
            Path(name).symlink_to(CURRENT / name)
    configure()
    if service:
        register(platform)
    print(f"YIA {tag} 설치 완료 · .env와 config를 확인하고 ./login.sh와 ./start.sh를 실행하세요.")


def latest(client, installed, platform):
    response = client.get(f"https://api.github.com/repos/{REPO}/releases/latest")
    if response.status_code == 404:
        raise ValueError("공개된 정식 릴리스를 찾지 못했습니다.")
    release = response.raise_for_status().json()
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("정식 릴리스만 설치할 수 있습니다.")
    if version(tag) <= version(installed):
        return None
    name = f"yia-{tag}-{platform}.tar.gz"
    assets = [asset for asset in release["assets"] if asset["name"] == name]
    if len(assets) != 1 or not re.fullmatch(r"sha256:[a-f0-9]{64}", assets[0].get("digest") or ""):
        raise ValueError(f"{name} 또는 SHA-256 정보가 없습니다.")
    return tag, name, assets[0]["digest"][7:]


def download(client, tag, name, digest, archive):
    sha = hashlib.sha256()
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    with client.stream("GET", url, follow_redirects=True) as response, archive.open("xb") as fp:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            if fp.tell() + len(chunk) > MAX_ARCHIVE:
                raise ValueError("배포 파일이 너무 큽니다.")
            sha.update(chunk)
            fp.write(chunk)
    if sha.hexdigest() != digest:
        raise ValueError("배포 파일의 SHA-256이 일치하지 않습니다.")


def unpack(archive, directory, tag, platform):
    # Only regular files in this tag's payload can become part of an installation.
    prefix = f"yia/app/{tag}/"
    remaining = MAX_ARCHIVE
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            remaining -= member.size
            if remaining < 0 or not member.isfile():
                raise ValueError("허용되지 않은 압축 항목입니다.")
            if member.name in {"yia/" + name for name in ENTRYPOINTS}:
                rel = "bin/" + member.name.removeprefix("yia/")
            elif member.name.startswith(prefix):
                rel = member.name[len(prefix) :]
            else:
                raise ValueError("예상하지 못한 배포 경로입니다.")
            if any(part in {"", ".", ".."} for part in rel.split("/")):
                raise ValueError("잘못된 압축 경로입니다.")
            path = directory / tag / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            path.chmod(0o700 if path.suffix == ".sh" else 0o600)
    payload = directory / tag
    if metadata(payload) != (tag, platform):
        raise ValueError("다운로드한 배포판을 확인하세요.")
    required = [
        "bootstrap.sh",
        ".env.example",
        "scripts/service.sh",
        "deploy/load-env.sh",
        *("bin/" + name for name in ENTRYPOINTS),
        *(f"scripts/{platform}/{name}.sh" for name in ("start", "stop", "status")),
    ]
    if not all((payload / name).is_file() for name in required):
        raise ValueError("배포판에 필수 파일이 누락되었습니다.")
    return payload


def running():
    result = subprocess.run([".venv/bin/yia", "status"], capture_output=True, text=True)
    if result.returncode == 0:
        return True
    if result.returncode == 1 and result.stdout.strip() == "stopped":
        return False
    raise RuntimeError("YIA의 실행 상태를 확인할 수 없습니다.")


def start():
    subprocess.run(["./start.sh"], check=True)
    for _ in range(12):
        if running():
            time.sleep(1)
            if running():
                return
        time.sleep(0.5)
    raise RuntimeError("새 프로세스의 기동을 확인하지 못했습니다.")


def activate(previous, payload):
    # sync-env can add settings and update its template record. Never replace the DB.
    before = {}
    for path in [Path(".env"), Path("data/env-template.json")]:
        if path.is_symlink():
            raise ValueError(f"{path} 경로를 확인하세요.")
        before[path] = path.read_bytes() if path.exists() else None
    restart = running()
    if restart:
        subprocess.run(["./stop.sh"], check=True)
        if running():
            raise RuntimeError("기존 프로세스를 중지할 수 없습니다.")
    try:
        switch(payload)
        configure()
        if restart:
            start()
    except BaseException:
        if restart and CURRENT.resolve() == payload.resolve():
            subprocess.run(["./stop.sh"], check=False)
        switch(previous)
        for path, content in before.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content)
        print("업데이트 실패 · 이전 버전으로 복구했습니다.", file=sys.stderr)
        if restart:
            start()
        raise


def update(client, check):
    previous = CURRENT.readlink()
    installed, platform = metadata(previous)
    candidate = latest(client, installed, platform)
    if candidate is None:
        print(f"YIA {installed} · 설치할 새 버전이 없습니다.")
        return
    tag, name, digest = candidate
    print(f"설치 버전 {installed} · 최신 버전 {tag}", flush=True)
    if check:
        return
    payload = Path("app", tag)
    if payload.exists() or payload.is_symlink():
        raise ValueError(f"{payload} 폴더가 이미 있습니다. 이전 설치를 확인하세요.")
    with tempfile.TemporaryDirectory(dir="app") as tmp:
        archive = Path(tmp) / name
        download(client, tag, name, digest, archive)
        unpack(archive, Path(tmp), tag, platform).rename(payload)
    try:
        # Build at its permanent path so venv shebangs stay valid after activation.
        subprocess.run([payload / "bootstrap.sh", "--prepare"], check=True)
        activate(previous, payload)
    except BaseException:
        if CURRENT.resolve() != payload.resolve():
            shutil.rmtree(payload)
        raise
    print(f"YIA {tag} 업데이트 완료")


def main():
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("install").add_argument("--service", action="store_true")
    subs.add_parser("update").add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    with Path(".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "install":
            install(Path(__file__).resolve().parent.relative_to(Path.cwd()), args.service)
        else:
            with httpx.Client(timeout=60) as client:
                update(client, args.check)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("다른 설치 또는 업데이트가 진행 중입니다.")
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.CalledProcessError,
        tarfile.TarError,
        httpx.HTTPError,
    ) as exc:
        sys.exit(f"YIA 설치 또는 업데이트 실패 · {exc}")
