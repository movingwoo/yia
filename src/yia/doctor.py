"""Local installation checks. Never start the bot, open its DB or send a model turn."""

import asyncio
import configparser
import os
import plistlib
import sys
import tomllib
from dataclasses import replace
from pathlib import Path
from xml.parsers.expat import ExpatError
from zoneinfo import ZoneInfoNotFoundError

from . import envsync
from .backends.factory import build_registry, prepare_model_environment
from .cluster import tls
from .core.models import ProviderUnavailable
from .settings import Settings, blocked_api_keys, with_worker_profile


def service_files():
    if sys.platform == "darwin":
        yield "LaunchAgent", Path.home() / "Library/LaunchAgents/com.movingwoo.yia.plist"
    elif sys.platform == "linux":
        config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
        yield "systemd 사용자", config / "systemd/user/yia.service"
        yield "systemd 시스템", Path("/etc/systemd/system/yia.service")


def service_directory(path):
    if path.suffix == ".plist":
        return plistlib.loads(path.read_bytes())["WorkingDirectory"]
    unit = configparser.ConfigParser(interpolation=None, strict=False)
    unit.read_string(path.read_text())
    return unit["Service"]["WorkingDirectory"].strip('"')


def check_services():
    found = False
    warning = False
    for name, path in service_files():
        try:
            if not path.exists() and not path.is_symlink():
                continue
            found = True
            root = Path(service_directory(path))
            if root.is_absolute() and root.resolve() == Path.cwd():
                print(f"[정상] {name} 자동 시작 설정 · 현재 설치 폴더")
            else:
                print(f"[주의] {name} 자동 시작 설정이 다른 설치 폴더를 가리킵니다.")
                warning = True
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            RuntimeError,
            configparser.Error,
            ExpatError,
        ):
            print(f"[주의] {name} 자동 시작 설정의 WorkingDirectory를 확인하세요.")
            warning = True
    if not found and not warning:
        print("[정보] 자동 시작 설정 없음 · 수동 실행 가능")
    return int(warning)


def check_directory(name, path, *, writable=True):
    # Missing directories are created on first start. Inspect the parent without writing.
    try:
        parent = path
        while not parent.exists() and parent != parent.parent and not parent.is_symlink():
            parent = parent.parent
        access = os.R_OK | os.X_OK
        if parent != path or writable:
            access |= os.W_OK
        if parent.is_dir() and os.access(parent, access):
            if parent == path:
                print(f"[정상] {name} 경로")
            else:
                print(f"[정보] {name} · 기동 시 생성")
            return 0
    except OSError:
        pass
    print(f"[오류] {name} 경로와 접근 권한을 확인하세요.")
    return 2


def check_paths(config):
    result = max(
        check_directory("data", Path.cwd() / "data"),
        check_directory("runtime", config.runtime),
        check_directory("runtime/jobs", config.runtime / "jobs"),
        check_directory("YIA_WORKSPACE_DIR", config.workspace_dir, writable=False),
    )
    if config.mode == "worker":
        try:
            tls.worker_context()
            print("[정상] 워커 인증서와 허브 인증서")
        except tls.CertificateError:
            print("[오류] 워커 등록과 data/tls의 인증서, 개인 키 권한을 확인하세요.")
            result = 2
    return result


def configuration():
    _, text = envsync.read_local()
    local = envsync.parse(text.replace("\r\n", "\n"), envsync.LOCAL)
    env = {**os.environ, **local}
    blocked = blocked_api_keys(env)
    if blocked:
        raise envsync.ConfigError("API 인증 환경변수를 제거하세요 · " + ", ".join(sorted(blocked)))
    for key in local:
        if not key.startswith(("TELEGRAM_", "YIA_")) and key not in {
            "DISABLE_AUTOUPDATER",
            "CLAUDE_CODE_OAUTH_TOKEN",
        }:
            raise envsync.ConfigError(f"실행 스크립트에서 지원하지 않는 .env 항목 · {key}")
    try:
        env = with_worker_profile(env)
    except (OSError, ValueError, RecursionError):
        raise envsync.ConfigError("data/tls/worker.json 등록 정보를 확인하세요.") from None
    missing = envsync.missing_required(env)
    if missing:
        raise envsync.ConfigError("필수 설정 누락 · " + ", ".join(missing))
    try:
        return Settings.load(env), local
    except ZoneInfoNotFoundError:
        raise envsync.ConfigError("YIA_TIMEZONE 시간대 설정을 확인하세요.") from None
    except tomllib.TOMLDecodeError:
        raise envsync.ConfigError("프로바이더와 프로젝트 설정의 TOML 형식을 확인하세요.") from None
    except OSError as exc:
        # Report the setting, never the operator's path or the underlying exception.
        for key, default in (
            ("YIA_PERSONA_FILE", "config/persona.md"),
            ("YIA_BASE_INSTRUCTIONS_FILE", "config/base_instructions.md"),
            ("YIA_PROVIDERS_FILE", "config/providers.toml"),
            ("YIA_PROJECTS_FILE", "config/projects.toml"),
        ):
            if exc.filename == env.get(key, default):
                raise envsync.ConfigError(f"{key} 파일과 읽기 권한을 확인하세요.") from None
        raise


async def check_logins(config):
    # Codex needs an existing cwd even for an account query before the first start.
    if not config.workspace_dir.is_dir():
        config = replace(config, workspace_dir=Path.cwd())
    registry = build_registry(config)
    result = 0
    try:
        for name in config.providers:
            try:
                async with asyncio.timeout(20), registry.acquire(name):
                    print(f"[정상] {name} 구독 로그인")
            except ProviderUnavailable:
                print(f"[오류] {name} 구독 계정으로 다시 로그인하세요.")
                result = 2
            except Exception:
                # SDK exceptions can contain account details or subprocess output.
                print(f"[오류] {name} 번들 CLI 실행과 로그인 상태를 확인하세요.")
                result = 2
    finally:
        await registry.close()
    return result


def diagnose(*, skip_login=False):
    result = check_services()
    drift = envsync.run(check=True)
    if drift == 2:
        return 2
    if drift:
        print("[주의] 설정 동기화 필요 · .venv/bin/yia sync-env")
    try:
        config, local = configuration()
    except envsync.ConfigError as exc:
        print(f"[오류] {exc}")
        return 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, OverflowError):
        print("[오류] .env 설정과 config 파일, YIA_WORKSPACE_DIR 경로를 확인하세요.")
        return 2
    print(f"[정상] 설정 · {config.mode}")
    result = max(result, drift, check_paths(config))
    if skip_login:
        print("[정보] 구독 로그인 점검 생략")
        return result
    prepare_model_environment()
    if "CLAUDE_CODE_OAUTH_TOKEN" in local:
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = local["CLAUDE_CODE_OAUTH_TOKEN"]
    try:
        return max(result, asyncio.run(check_logins(config)))
    except Exception:
        print("[오류] 구독 로그인 점검을 완료하지 못했습니다. 설치 상태를 확인하세요.")
        return 2
