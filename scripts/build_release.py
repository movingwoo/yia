"""Build a reproducible, platform-specific YIA source distribution for install.sh."""

import argparse
import gzip
import hashlib
import io
import json
import re
import tarfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {"linux": "Linux", "macos": "Darwin"}
DOCS = (
    "README",
    "acceptance",
    "architecture",
    "cluster",
    "commands",
    "operations",
    "release",
    "security",
)
CONFIG = (
    "base_instructions.md",
    "persona.example.md",
    "projects.example.toml",
    "providers.example.toml",
)


def release_tag(root, tag):
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("Expected a stable X.Y.Z package version")
    if tag is not None and tag != "v" + version:
        raise ValueError(f"Tag {tag!r} does not match pyproject.toml v{version}")
    return "v" + version


def payload(root, platform):
    # Enumerate distributable files. A checkout may also contain live bot credentials.
    files = [
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        ".env.example",
        "LICENSE",
        "README.md",
        "CHANGELOG.md",
        "scripts/service.sh",
        "deploy/load-env.sh",
        *(f"config/{name}" for name in CONFIG),
        *(f"doc/{name}.md" for name in DOCS),
        *(f"scripts/{platform}/{action}.sh" for action in ("start", "stop", "status")),
    ]
    if platform == "macos":
        files.extend(["deploy/launchd/com.movingwoo.yia.plist", "deploy/launchd/run-with-env.sh"])
    else:
        files.append("deploy/systemd/yia.service")
    for path in sorted((root / "src/yia").rglob("*")):
        if path.suffix in {".py", ".sql"} and "__pycache__" not in path.parts:
            files.append(path.relative_to(root).as_posix())
    for name in files:
        path = root / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Missing or linked input: {name}")
        yield name, path.read_bytes()


def build(root, output, platform, tag=None):
    root = root.resolve()
    tag = release_tag(root, tag)
    os_name = PLATFORMS[platform]
    release = root / "deploy/release"
    base = f"app/{tag}/"
    files = {base + name: data for name, data in payload(root, platform)}
    template = files[base + ".env.example"]
    for line in template.decode().splitlines():
        key, _, value = line.partition("=")
        if key.strip().endswith(("_TOKEN", "_KEY", "_SECRET")) and value.strip():
            raise ValueError("Release template must not contain credentials")
    if platform == "macos":
        name = base + ".env.example"
        files[name] = files[name].replace(b"YIA_HOST_NAME=linux\n", b"YIA_HOST_NAME=mac\n")
    files[base + "release.json"] = json.dumps({"tag": tag, "platform": platform}).encode()
    for script in ("manage.py", "bootstrap.sh", "login.sh"):
        files[base + script] = (release / script).read_bytes()
    commands = {
        "install": f'payload=./app/{tag}\nif [ -L current ]; then payload=./current; fi\nexec "$payload/bootstrap.sh"',
        "update": "exec ./.venv/bin/python -I current/manage.py update",
        "login": "exec ./current/login.sh",
        **{
            action: f"exec ./scripts/{platform}/{action}.sh"
            for action in ("start", "stop", "status")
        },
    }
    for name, command in commands.items():
        files[name + ".sh"] = (
            "#!/bin/sh\nset -eu\numask 077\n"
            'CDPATH="" cd -P "$(dirname "$0")" || exit 2\n'
            f'[ "$(uname -s)" = {os_name} ] || {{ echo "{os_name} 전용 배포판입니다." >&2; exit 2; }}\n'
            + (
                ""
                if name == "install"
                else '[ -x .venv/bin/yia ] || { echo "./install.sh를 먼저 실행하세요." >&2; exit 2; }\n'
            )
            + command
            + ' "$@"\n'
        ).encode()
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"yia-{tag}-{platform}.tar.gz"
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(mode="w", fileobj=gz) as tar,
    ):
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo("yia/" + name)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=PLATFORMS)
    parser.add_argument("--tag", help="Check the pushed tag against the package version")
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    checksums = []
    for platform in [args.platform] if args.platform else PLATFORMS:
        path = build(ROOT, args.output, platform, args.tag)
        print(path)
        checksums.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n")
    if not args.platform:
        (args.output / "SHA256SUMS").write_text("".join(checksums))
