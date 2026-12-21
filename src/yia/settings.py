import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from pathlib import Path
from zoneinfo import ZoneInfo

from yia.workspace import within

BAD_KEYS = {
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "OPENAI_BASE_URL",
}
HOST_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
WORKER_PROFILE = Path("data/tls/worker.json")
WORKER_FIELDS = {
    "YIA_HOST_NAME",
    "YIA_HUB_ADDRESS",
    "YIA_HUB_PORT",
    "TELEGRAM_ALLOWED_USER_IDS",
    "YIA_GROUP_ID",
    "YIA_GENERAL_TOPIC_ID",
    "YIA_NOTIFY_TARGET",
}


def worker_environment(env, profile):
    if (
        not isinstance(profile, dict)
        or profile.keys() != WORKER_FIELDS
        or not all(isinstance(value, str) for value in profile.values())
    ):
        raise ValueError("워커 등록 정보 오류")
    result = dict(env, YIA_MODE="worker")
    for name, value in profile.items():
        if not result.get(name):
            result[name] = value
    return result


def with_worker_profile(env):
    if env.get("YIA_MODE", "worker") == "worker" and WORKER_PROFILE.exists():
        return worker_environment(env, json.loads(WORKER_PROFILE.read_text()))
    return env


def host_settings(env):
    host = env.get("YIA_HOST_NAME", "linux")
    default_address = "0.0.0.0" if env.get("YIA_MODE") == "auto" else "127.0.0.1"
    address = (env.get("YIA_HUB_ADDRESS") or default_address).strip()
    port = int(env.get("YIA_HUB_PORT") or "9743")
    if not HOST_NAME.fullmatch(host) or not address or not 1 <= port <= 65535:
        raise ValueError("서버 이름과 허브 주소, 포트 설정 오류")
    return host, address, port


def telegram_policy(env):
    users = frozenset(int(i) for i in env["TELEGRAM_ALLOWED_USER_IDS"].split(","))
    notify = env.get("YIA_NOTIFY_TARGET") or str(min(users))
    group = int(env.get("YIA_GROUP_ID") or "0")
    general = int(env.get("YIA_GENERAL_TOPIC_ID") or "0")
    if (
        min(users) < 1
        or group > 0
        or general not in {0, 1}
        or not re.fullmatch(r"-?\d+(?::\d+)?", notify)
        or (not notify.startswith("-") and int(notify.split(":")[0]) not in users)
        or (notify.startswith("-") and int(notify.split(":")[0]) != group)
    ):
        raise ValueError("Telegram 접근 설정 또는 알림 대상 오류")
    return users, group, general, notify


def validate_worker_profile():
    """Check the restored registration in isolation, before applying local overrides."""
    profile = with_worker_profile({})
    # A registered endpoint must not fall back to standalone loopback defaults.
    if not profile.get("YIA_HUB_ADDRESS") or not profile.get("YIA_HUB_PORT"):
        raise ValueError("워커의 허브 주소 또는 포트 누락")
    host_settings(profile)
    telegram_policy(profile)


def blocked_api_keys(env):
    return BAD_KEYS.intersection(env) | {
        key
        for key in ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
        if env.get(key) in ("1", "true")
    }


def peer_addresses(value, default_port):
    peers = []
    for entry in value.split(","):
        if not entry.strip():
            continue
        address, _, port = entry.strip().partition(":")
        ip = IPv4Address(address)
        port = int(port or default_port)
        if ip.is_multicast or ip.is_unspecified or ip.is_reserved or not 1 <= port <= 65535:
            raise ValueError("잘못된 YIA_PEERS 주소")
        peers.append((str(ip), port))
    return tuple(dict.fromkeys(peers))


def mac_address(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}", value
    ):
        return None
    raw = bytes(int(part, 16) for part in value.split(":"))
    return raw.hex(":") if any(raw) and (raw[0] & 1) == 0 else None


def wake_macs(value):
    pins = {}
    for item in value.split(","):
        if not item.strip():
            continue
        name, _, address = item.strip().partition("=")
        mac = mac_address(address)
        if not HOST_NAME.fullmatch(name) or name in pins or not mac:
            raise ValueError("YIA_WAKE_MACS의 서버 이름과 유선 MAC 주소를 확인하세요.")
        pins[name] = mac
    return pins


@dataclass(frozen=True)
class Project:
    path: Path
    provider: str
    auto_allow: tuple[str, ...]
    trusted_edits: bool


def projects(env):
    path = Path(env.get("YIA_PROJECTS_FILE", "config/projects.toml"))
    if not path.exists() and "YIA_PROJECTS_FILE" not in env:
        return {}
    result = {}
    for name, info in tomllib.loads(path.read_text()).get("projects", {}).items():
        root = Path(info["path"]).expanduser()
        auto = tuple(info.get("auto_allow", ["Read", "Glob", "Grep"]))
        trusted = info.get("trusted_edits", False)
        if (
            not re.fullmatch(r"[\w.-]+", name)
            or not root.is_absolute()
            or not root.is_dir()
            or root.resolve() == Path("/")
            or Path.cwd().is_relative_to(root.resolve())
            or root.resolve().is_relative_to(Path.cwd() / "data")
            or root.resolve().is_relative_to(Path.cwd() / "runtime")
            or root.resolve().is_relative_to(Path.cwd() / "config")
            or root.resolve().is_relative_to(Path.cwd() / "src")
            or info["provider"] not in {"codex", "claude"}
            or type(trusted) is not bool
            or set(auto) - {"Read", "Grep", "Glob"}
        ):
            raise ValueError("프로젝트 등록 오류")
        result[name] = Project(root.resolve(strict=True), info["provider"], auto, trusted)
    return result


@dataclass(frozen=True)
class Provider:
    enabled: bool = True
    model: str = ""
    max_concurrent: int = 1
    reasoning_effort: str | None = None


def providers(env):
    path = Path(env.get("YIA_PROVIDERS_FILE", "config/providers.toml"))
    raw = (
        tomllib.loads(path.read_text())
        if path.exists() or "YIA_PROVIDERS_FILE" in env
        else {"providers": {"codex": {"max_concurrent": 2}}}
    )
    choices = {}
    for name, info in raw["providers"].items():
        if name not in {"codex", "claude"} or not isinstance(info, dict):
            raise ValueError("알 수 없는 백엔드")
        defaults = {"reasoning_effort": "low"} if name == "codex" else {}
        item = Provider(**(defaults | info))
        efforts = {"low", "medium", "high", "xhigh", "max"}
        if name == "codex":
            efforts.update({"minimal", "ultra", "persistent"})
        if (
            type(item.enabled) is not bool
            or type(item.max_concurrent) is not int
            or item.max_concurrent < 1
            or not isinstance(item.model, str)
            or (item.reasoning_effort is not None and item.reasoning_effort not in efforts)
        ):
            raise ValueError("백엔드 설정 오류")
        if item.enabled:
            choices[name] = item
    routes = raw.get("routing", {})
    default = routes.get("default", "codex")
    chat, scheduled = routes.get("chat", default), routes.get("scheduled", default)
    if not choices or chat not in choices or scheduled not in choices:
        raise ValueError("사용 불가 기본 백엔드")
    return choices, chat, scheduled


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    users: frozenset[int]
    host: str
    identity: str
    base: str
    persona: str
    runtime: Path
    workspace_dir: Path
    threshold: float
    web: str
    timezone: ZoneInfo
    timeout: int
    providers: dict[str, Provider]
    chat: str
    scheduled: str
    notify: str
    repository: str
    github_token: str = field(repr=False)
    version_dir: Path | None = None
    projects: dict[str, Project] = field(default_factory=dict)
    group: int = 0
    general: int = 0
    grace: int = 30
    mode: str = "standalone"
    hub_address: str = "127.0.0.1"
    hub_port: int = 9743
    pair_owner: int | None = None
    hub_public_address: str = ""
    peers: tuple[tuple[str, int], ...] = ()
    yolo: bool = False
    wake_macs: dict[str, str] = field(default_factory=dict, repr=False)

    @classmethod
    def load(cls, env=None):
        if env is None:
            env = with_worker_profile(os.environ)
        if blocked_api_keys(env):
            raise ValueError("API 인증 환경변수 감지")
        mode = env.get("YIA_MODE", "standalone")
        host, hub_address, hub_port = host_settings(env)
        peers = ()
        if mode == "auto":
            IPv4Address(hub_address)
            peers = peer_addresses(env.get("YIA_PEERS", ""), hub_port)
        token = "" if mode == "worker" else env["TELEGRAM_BOT_TOKEN"].strip()
        users, group, general, notify = telegram_policy(env)
        owner = int(env.get("YIA_PAIR_OWNER_ID") or 0) or None
        threshold = float(env.get("YIA_COMPACT_THRESHOLD", "0.75"))
        timeout = int(env.get("YIA_APPROVAL_TIMEOUT_SECONDS", "600"))
        web = env.get("YIA_WEB_SEARCH", "live")
        identity = env.get("YIA_IDENTITY", "owner")
        if (
            mode not in {"standalone", "hub", "worker", "auto"}
            or (mode != "worker" and ":" not in token)
            or (owner is not None and owner not in users)
            or not identity.strip()
            or not 0 < threshold <= 1
            or not 1 <= timeout <= 3600
            or web not in {"live", "cached", "disabled", "indexed"}
        ):
            raise ValueError("환경 설정 오류")
        persona = Path(env.get("YIA_PERSONA_FILE", "config/persona.md")).read_text().strip()
        base = (
            Path(env.get("YIA_BASE_INSTRUCTIONS_FILE", "config/base_instructions.md"))
            .read_text()
            .strip()
        )
        if not persona or not base:
            raise ValueError("지시문 누락")
        runtime = Path("runtime").resolve()
        workspace = env.get("YIA_WORKSPACE_DIR", "").strip()
        workspace_dir = (
            Path(workspace).expanduser().resolve() if workspace else runtime / "workspace"
        )
        yolo = env.get("YIA_YOLO", "false").strip().lower()
        if yolo not in {"true", "false"}:
            raise ValueError("YIA_YOLO는 true 또는 false만 허용합니다.")
        if within(Path.home().resolve(), workspace_dir):
            raise ValueError("일반 채팅 작업 경로는 전용 폴더를 지정하세요.")
        if workspace_dir.exists() and not workspace_dir.is_dir():
            raise ValueError("일반 채팅 작업 경로가 폴더가 아닙니다.")
        grace = int(env.get("YIA_JOB_GRACE_MINUTES", "30"))
        repository = env.get("YIA_GITHUB_REPOSITORY", "")
        if grace < 0 or (repository and not re.fullmatch(r"[\w.-]+/[\w.-]+", repository)):
            raise ValueError("예약 유예 시간 또는 저장소 오류")
        return cls(
            token,
            users,
            host,
            identity,
            base,
            persona,
            runtime,
            workspace_dir,
            threshold,
            web,
            ZoneInfo(env.get("YIA_TIMEZONE", "Asia/Seoul")),
            timeout,
            *providers(env),
            notify,
            repository,
            env.get("YIA_GITHUB_TOKEN", ""),
            Path(env["YIA_VERSION_DIR"]).expanduser() if env.get("YIA_VERSION_DIR") else None,
            projects(env),
            group,
            general,
            grace,
            mode,
            hub_address,
            hub_port,
            owner,
            env.get("YIA_HUB_PUBLIC_ADDRESS", "").strip(),
            peers,
            yolo == "true",
            wake_macs(env.get("YIA_WAKE_MACS", "")),
        )
