import argparse
import asyncio
import logging
import os
import re
import signal
from pathlib import Path

from telegram import Bot
from telegram.error import InvalidToken

from . import envsync, lifecycle
from .adapters.telegram import TelegramAdapter
from .backends.factory import build_registry, prepare_model_environment
from .cluster import tls
from .cluster.discovery import ConfigurationError
from .cluster.failover import Failover
from .cluster.worker import Worker
from .core.models import ProviderUnavailable
from .core.router import Router
from .core.service import ConversationService
from .health.checks import HealthCheck
from .scheduler.runner import Runner
from .settings import Settings
from .storage.sqlite import SQLite


class Masked(logging.Formatter):
    def __init__(self, token):
        super().__init__("%(asctime)s %(levelname)s %(message)s")
        self.token = token

    def format(self, record):
        message = super().format(record)
        return re.sub(
            r"bot\d+:[\w-]+",
            "bot[redacted]",
            message.replace(self.token, "[redacted]") if self.token else message,
        )


async def run(config):
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown.set)
    for directory in (config.workspace_dir, config.runtime / "jobs"):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if config.workspace_dir != config.runtime / "workspace":
        logging.info("chat_workspace=custom")
    store = SQLite(Path("data/yia.db"))
    registry = build_registry(config)
    try:
        service = ConversationService(
            store, registry, config.identity, config.persona, config.threshold, store.metric
        )
        router = Router(config, store)

        def create_adapter(worker):
            if worker:
                ui = Worker(config, service, router)
            else:
                ui = TelegramAdapter(Bot(config.token), config, service, router)
            ui.background.append(HealthCheck(config, store, service, ui.notify).run)
            ui.background.append(Runner(config, store, service, ui.deliver).run)
            return ui

        logging.info("mode=%s host=%s", config.mode, config.host)
        if config.mode == "auto":
            return await Failover(config, store, create_adapter).run(shutdown)
        adapter = create_adapter(config.mode == "worker")
        if config.mode == "worker":
            return await adapter.run(shutdown)
        return await adapter.poll(shutdown)
    finally:
        await registry.close()
        store.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="yia")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("start", "stop", "status", "run", "init-tls", "join"):
        actions.add_parser(name)
    doctor = actions.add_parser("doctor", help="설정, 경로, 자동 시작과 구독 로그인 점검")
    doctor.add_argument("--skip-login", action="store_true", help="구독 로그인 조회 생략")
    sync = actions.add_parser("sync-env", help=".env.example 기준으로 로컬 설정 동기화")
    sync.add_argument("--check", action="store_true", help="파일을 변경하지 않고 점검")
    sync.add_argument(
        "--use-default",
        metavar="KEY",
        action="append",
        default=[],
        help="지정한 일반 설정에 예시 기본값 적용 (여러 번 지정 가능)",
    )
    args = parser.parse_args()
    action = args.action
    if action == "doctor":
        from .doctor import diagnose

        return diagnose(skip_login=args.skip_login)
    if action == "sync-env":
        return envsync.run(check=args.check, use_default=args.use_default)
    if action == "join":
        from .cluster.join import join

        return join()
    if action == "init-tls":
        try:
            fingerprint = tls.generate()
        except FileExistsError:
            print("기존 인증서와 개인 키를 보존합니다.")
            return 2
        print(f"공개 인증서 data/tls/local.crt · SHA-256 {fingerprint}")
        return 0
    if action == "stop":
        return lifecycle.stop()
    if action == "status":
        pid = lifecycle.running_pid()
        print(f"running pid={pid}" if pid else "stopped")
        return 0 if pid else 1
    try:
        # A background run inherits its lock and the environment already checked by start.
        if action == "start" or "YIA_LOCK_FD" not in os.environ:
            envsync.check_startup()
        config = Settings.load()
    except (KeyError, ValueError, OSError, TypeError, AttributeError) as exc:
        print(f"설정 오류 ({type(exc).__name__}). .env, API 키 환경변수, config 확인.")
        return 2
    if action == "start":
        return lifecycle.start()
    handler = logging.StreamHandler()
    handler.setFormatter(Masked(config.token))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    for library in ("httpx", "httpcore", "telegram", "openai_codex", "claude_agent_sdk"):
        logging.getLogger(library).setLevel(logging.CRITICAL)
    prepare_model_environment()
    os.environ["PTB_TIMEDELTA"] = "1"
    lock = lifecycle.inherit_or_acquire()
    if not lock:
        return 3
    with lock:
        try:
            return asyncio.run(run(config))
        except ConfigurationError as exc:
            logging.error("cluster_configuration_error %s", exc)
            return 2
        except tls.CertificateError as exc:
            logging.error(
                "data/tls 인증서, 키 권한, 서버 이름 확인 (%s)", type(exc.__cause__).__name__
            )
            return 2
        except (InvalidToken, ProviderUnavailable):
            return 2
        except Exception as exc:
            logging.error("run_failed type=%s", type(exc).__name__)
            return 1
