"""Compare local settings with the shipped template without evaluating or logging values."""

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from .settings import WORKER_FIELDS, WORKER_PROFILE, validate_worker_profile

TEMPLATE = Path(".env.example")
LOCAL = Path(".env")
BASELINE = Path("data/env-template.json")
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ConfigError(ValueError):
    """Only include public key names and line numbers in these messages."""


def parse(text, path):
    values = {}
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not KEY.fullmatch(key) or "\0" in value:
            raise ConfigError(f"{path} {number}행의 KEY=value 형식을 확인하세요.")
        if key in values:
            raise ConfigError(f"{path} {number}행에 {key} 항목이 중복됩니다.")
        values[key] = value
    return values


def local_info():
    try:
        info = LOCAL.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ConfigError(".env는 심볼릭 링크가 아닌 일반 파일이어야 합니다.")
    return info


def read_local():
    info = local_info()
    if info is None:
        return None, ""
    with os.fdopen(os.open(LOCAL, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        return info, file.read().decode("utf-8")


def revision(info):
    # Reading a file can change its access time without changing its contents.
    return info and (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def write_private(path, content, previous=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as file:
        tmp = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o600)
            file.write(content.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
            if path == LOCAL and revision(local_info()) != revision(previous):
                raise ConfigError("처리 중 .env가 바뀌었습니다. 다시 실행하세요.")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def merge(template, local, defaults, use_default, worker, *, restore_worker=False):
    """Keep the original lines, including empty values and local comments."""
    values = parse(local, LOCAL)
    renamed = {}
    for line in template.splitlines():
        if not line.startswith("# @rename "):
            continue
        fields = line.split()
        if len(fields) != 4:
            raise ConfigError(".env.example의 이름 변경 규칙을 확인하세요.")
        old, new = fields[2:]
        if not KEY.fullmatch(old) or old in defaults or new not in defaults:
            raise ConfigError(".env.example의 이름 변경 규칙을 확인하세요.")
        if old in values:
            if new in values:
                raise ConfigError(f"{old}와 {new}가 모두 존재합니다. 사용할 항목을 결정하세요.")
            renamed[old] = new
            values[new] = values.pop(old)
    for key in use_default:
        if key not in defaults or re.search(r"TOKEN|PASSWORD|SECRET|_KEY$|^TELEGRAM_", key):
            raise ConfigError("기본값 적용 대상은 예시 파일에 있는 일반 설정만 가능합니다.")
    mode = (
        defaults.get("YIA_MODE") if "YIA_MODE" in use_default else values.get("YIA_MODE", "worker")
    )
    if worker and (mode == "worker" or restore_worker):
        # Blank settings allow the existing worker profile to supply its own values.
        defaults = defaults.copy()
        for key in WORKER_FIELDS & defaults.keys():
            if key not in use_default:
                defaults[key] = ""
        if "YIA_MODE" in defaults and (restore_worker or "YIA_MODE" not in values):
            defaults["YIA_MODE"] = "worker"

    added = [key for key in defaults if key not in values]
    reset = [
        key
        for key in defaults
        if (key in use_default or restore_worker) and key in values and values[key] != defaults[key]
    ]
    lines = local.split("\n") if local else []
    for i, line in enumerate(lines):
        key, sep, value = line.partition("=")
        if sep and (key in renamed or key in reset):
            key = renamed.get(key, key)
            lines[i] = key + "=" + (defaults[key] if key in reset else value)
    if added:
        if lines and not lines[-1]:
            lines.pop()
        notes = []
        for line in template.splitlines():
            if line.startswith("# @rename "):
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                notes.append(line)
                continue
            key = line.partition("=")[0]
            if key in added:
                lines.extend(notes)
                lines.append(f"{key}={defaults[key]}")
            notes.clear()
        lines.append("")
    return "\n".join(lines), added, renamed, reset, values.keys() - defaults.keys()


def _sync(*, check, use_default, startup):
    check = check or startup
    if startup and not TEMPLATE.exists():
        return 0, ""
    info, local = read_local()
    worker = WORKER_PROFILE.is_file()
    if info is None and (worker or (startup and os.getenv("TELEGRAM_ALLOWED_USER_IDS"))):
        if not startup:
            print("등록된 워커의 .env 없는 구성을 유지합니다.")
        return 0, ""
    template = TEMPLATE.read_text(encoding="utf-8")
    defaults = parse(template, TEMPLATE)
    if not defaults:
        raise ConfigError(".env.example에 설정이 없습니다.")
    # Only hash public example values. The baseline must never depend on local secrets.
    hashes = {key: hashlib.sha256(value.encode()).hexdigest() for key, value in defaults.items()}
    if BASELINE.is_symlink():
        raise ConfigError("data/env-template.json 경로를 확인하세요.")
    try:
        previous = json.loads(BASELINE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        previous = {}
    if not isinstance(previous, dict) or not all(KEY.fullmatch(key) for key in previous):
        previous = {}
    newline = "\r\n" if "\r\n" in local else "\n"
    normalized = local.replace("\r\n", "\n")
    # install.sh can create a blank standalone .env before the operator restores data/tls.
    # Only adopt a registered worker when the *entire* file is still the shipped example.
    restore_worker = (
        worker
        and not use_default
        and normalized == template
        and defaults.get("YIA_MODE") == "standalone"
        and not defaults.get("TELEGRAM_BOT_TOKEN")
        and not defaults.get("TELEGRAM_ALLOWED_USER_IDS")
    )
    if restore_worker:
        try:
            validate_worker_profile()
        except (ValueError, OSError, RecursionError):
            raise ConfigError("data/tls/worker.json 등록 정보를 확인하세요.") from None
    content, added, renamed, reset, extra = merge(
        template, normalized, defaults, use_default, worker, restore_worker=restore_worker
    )
    # Only preview the restored worker. Other pending edits must not mask missing settings.
    preview = content if restore_worker else normalized
    content = content.replace("\n", newline)
    permissions = info is not None and stat.S_IMODE(info.st_mode) != 0o600
    update = content != local or permissions
    pending = update or hashes != previous
    if startup and not pending:
        return 0, preview
    messages = []
    if info is None:
        messages.append(".env 생성")
    if permissions:
        messages.append("권한 600 적용")
    if not previous:
        messages.append("예시 기본값 최초 등록")
    adopted = hashes.keys() - previous.keys() - set(added) - set(renamed.values())
    changed = sorted(k for k in previous.keys() & hashes.keys() if previous[k] != hashes[k])
    for label, names in (
        ("추가", added),
        ("신규 예시 항목 (로컬 유지)", sorted(adopted) if previous else []),
        ("이름 변경", [f"{old}에서 {new}로" for old, new in renamed.items()]),
        ("기본값 변경 감지", changed),
        ("워커 등록 설정 복구" if restore_worker else "기본값 적용", reset),
        ("예시에서 삭제됨 (로컬 유지)", sorted(previous.keys() - hashes.keys() - renamed.keys())),
        ("로컬 전용 항목 유지", sorted(extra - previous.keys()) if not startup else []),
    ):
        if names:
            messages.append(label + " " + ", ".join(names))
    if not check:
        if update:
            write_private(LOCAL, content, info)
        if hashes != previous:
            write_private(BASELINE, json.dumps(hashes, sort_keys=True) + "\n")
    action = "점검" if check else "동기화"
    if check and pending:
        action += " (동기화 필요)"
    stream = sys.stderr if startup else sys.stdout
    print(f".env {action} · " + " · ".join(messages or ["변경 없음"]), file=stream)
    if startup:
        print("설정 동기화 명령 · .venv/bin/yia sync-env", file=stream)
        if changed:
            print("기존 값을 바꾸려면 .venv/bin/yia sync-env --use-default KEY", file=stream)
    return int(check and pending), preview


def sync(*, check=False, use_default=(), startup=False):
    status, _ = _sync(check=check, use_default=use_default, startup=startup)
    return status


def run_with_preview(*, check=True, use_default=(), startup=False):
    """Return the exit code and local settings for diagnosis. Never log the settings."""
    try:
        return _sync(check=check, use_default=use_default, startup=startup)
    except ConfigError as exc:
        print(f".env 점검 오류 · {exc}", file=sys.stderr)
    except (OSError, ValueError, RecursionError):
        print(
            ".env 점검 오류 · 파일 경로, 권한, 문자 인코딩과 기준 파일을 확인하세요.",
            file=sys.stderr,
        )
    return 2, ""


def run(*, check=False, use_default=(), startup=False):
    status, _ = run_with_preview(check=check, use_default=use_default, startup=startup)
    return status


def missing_required(env):
    required = ["TELEGRAM_ALLOWED_USER_IDS"]
    if env.get("YIA_MODE") != "worker":
        required.append("TELEGRAM_BOT_TOKEN")
    return [key for key in required if not env.get(key, "").strip()]


def check_startup():
    """Report drift without changing files or overriding the service environment."""
    run(startup=True)
    mode = os.getenv("YIA_MODE")
    if mode in (None, "worker") and WORKER_PROFILE.is_file():
        return
    missing = missing_required(os.environ)
    if missing:
        print("기동 환경에서 필수 설정 누락 · " + ", ".join(missing), file=sys.stderr)
